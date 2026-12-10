"""
Chart Builder — Streamlit in Snowflake app (first draft)

Users load data from:
  * an uploaded CSV file
  * an uploaded JSON file (array of records, nested objects, or NDJSON)
  * a Snowflake table / view (browse DB -> schema -> table)
  * a custom SQL query
  * a built-in sample dataset (for demos)

…then pick a chart type, map columns, filter, style and export.
"""

import io
import json

import numpy as np
import pandas as pd
import plotly.express as px
import streamlit as st

st.set_page_config(page_title="Chart Builder", page_icon="📊", layout="wide")


# ---------------------------------------------------------------------------
# Snowflake session (None when running locally without Snowflake)
# ---------------------------------------------------------------------------
def _get_session():
    try:
        from snowflake.snowpark.context import get_active_session

        return get_active_session()
    except Exception:
        return None


session = _get_session()


def quote_ident(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


@st.cache_data(ttl=600, show_spinner=False)
def sf_list(kind: str, database: str = "", schema: str = "") -> list:
    """List databases / schemas / tables+views the current role can see."""
    if kind == "databases":
        rows = session.sql("SHOW DATABASES").collect()
    elif kind == "schemas":
        rows = session.sql(f"SHOW SCHEMAS IN DATABASE {quote_ident(database)}").collect()
    else:  # tables + views
        loc = f"{quote_ident(database)}.{quote_ident(schema)}"
        rows = session.sql(f"SHOW TABLES IN SCHEMA {loc}").collect()
        rows += session.sql(f"SHOW VIEWS IN SCHEMA {loc}").collect()
    names = sorted({r["name"] for r in rows})
    if kind == "schemas":
        names = [n for n in names if n != "INFORMATION_SCHEMA"]
    return names


@st.cache_data(ttl=600, show_spinner="Loading from Snowflake…")
def sf_table(database: str, schema: str, table: str, limit: int) -> pd.DataFrame:
    fqn = f"{quote_ident(database)}.{quote_ident(schema)}.{quote_ident(table)}"
    return session.table(fqn).limit(limit).to_pandas()


@st.cache_data(ttl=600, show_spinner="Running query…")
def sf_query(sql: str, limit: int) -> pd.DataFrame:
    return session.sql(sql).limit(limit).to_pandas()


# ---------------------------------------------------------------------------
# File loaders
# ---------------------------------------------------------------------------
def load_csv(file, sep: str, encoding: str) -> pd.DataFrame:
    sep_map = {"Auto-detect": None, "Comma (,)": ",", "Semicolon (;)": ";", "Tab": "\t", "Pipe (|)": "|"}
    return pd.read_csv(file, sep=sep_map[sep], engine="python", encoding=encoding)


def parse_json(raw: bytes):
    text = raw.decode("utf-8-sig")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Newline-delimited JSON (one object per line)
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def record_paths(data) -> list:
    """Keys of a top-level object that hold lists of records, e.g. {"data": [...]}."""
    if isinstance(data, dict):
        return [k for k, v in data.items() if isinstance(v, list)]
    return []


def json_to_df(data, path: str | None) -> pd.DataFrame:
    if isinstance(data, dict):
        data = data[path] if path else [data]
    return pd.json_normalize(data)


def sample_data() -> pd.DataFrame:
    rng = np.random.default_rng(7)
    months = pd.date_range("2025-01-01", periods=12, freq="MS")
    regions = ["North", "South", "East", "West"]
    products = ["Basic", "Pro", "Enterprise"]
    rows = []
    for m in months:
        for r in regions:
            for p in products:
                units = int(rng.integers(20, 200))
                price = {"Basic": 20, "Pro": 55, "Enterprise": 140}[p]
                rows.append(
                    {"MONTH": m, "REGION": r, "PRODUCT": p, "UNITS": units,
                     "REVENUE": round(units * price * rng.uniform(0.85, 1.15), 2),
                     "SATISFACTION": round(rng.uniform(2.5, 5.0), 1)}
                )
    return pd.DataFrame(rows)


def clean_types(df: pd.DataFrame) -> pd.DataFrame:
    """Make text columns that really hold numbers or dates usable as such."""
    df = df.copy()
    for col in df.columns:
        s = df[col]
        if not (pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s)):
            continue
        non_null = s.dropna()
        if non_null.empty:
            continue
        # Snowflake DATE comes back as python date objects, NUMBER can come back as Decimal
        num = pd.to_numeric(non_null, errors="coerce")
        if num.notna().mean() >= 0.95:
            df[col] = pd.to_numeric(s, errors="coerce")
            continue
        if non_null.map(type).isin([str]).all() and non_null.astype(str).str.len().median() >= 6:
            dt = pd.to_datetime(non_null, errors="coerce", format="mixed")
            if dt.notna().mean() >= 0.95:
                df[col] = pd.to_datetime(s, errors="coerce", format="mixed")
                continue
        if non_null.map(lambda v: hasattr(v, "year") and hasattr(v, "month")).all():
            df[col] = pd.to_datetime(s, errors="coerce")
            continue
        # lists / dicts (e.g. un-normalised JSON or VARIANT) -> string so they can be grouped
        if non_null.map(lambda v: isinstance(v, (list, dict))).any():
            df[col] = s.map(lambda v: json.dumps(v) if isinstance(v, (list, dict)) else v)
    return df


# ---------------------------------------------------------------------------
# Sidebar: data source
# ---------------------------------------------------------------------------
st.sidebar.title("📊 Chart Builder")
st.sidebar.subheader("1. Data source")

sources = ["Upload CSV", "Upload JSON", "Snowflake table", "SQL query", "Sample data"]
if session is None:
    sources = [s for s in sources if not s.startswith(("Snowflake", "SQL"))]
source = st.sidebar.radio("Load data from", sources, label_visibility="collapsed")

df: pd.DataFrame | None = None
source_label = ""

try:
    if source == "Upload CSV":
        f = st.sidebar.file_uploader("CSV file", type=["csv", "txt", "tsv"])
        c1, c2 = st.sidebar.columns(2)
        sep = c1.selectbox("Delimiter", ["Auto-detect", "Comma (,)", "Semicolon (;)", "Tab", "Pipe (|)"])
        enc = c2.selectbox("Encoding", ["utf-8", "utf-8-sig", "latin-1", "cp1252"])
        if f:
            df, source_label = load_csv(f, sep, enc), f.name

    elif source == "Upload JSON":
        f = st.sidebar.file_uploader("JSON file", type=["json", "ndjson", "jsonl"])
        if f:
            data = parse_json(f.getvalue())
            paths = record_paths(data)
            path = None
            if paths:
                path = st.sidebar.selectbox("Records are under key", paths)
            df, source_label = json_to_df(data, path), f.name

    elif source == "Snowflake table":
        db = st.sidebar.selectbox("Database", sf_list("databases"), index=None, placeholder="Choose…")
        sch = st.sidebar.selectbox("Schema", sf_list("schemas", db) if db else [], index=None, placeholder="Choose…")
        tbl = st.sidebar.selectbox("Table / view", sf_list("tables", db, sch) if sch else [], index=None, placeholder="Choose…")
        limit = st.sidebar.number_input("Max rows", 100, 1_000_000, 50_000, step=10_000)
        if db and sch and tbl:
            df, source_label = sf_table(db, sch, tbl, int(limit)), f"{db}.{sch}.{tbl}"

    elif source == "SQL query":
        sql = st.sidebar.text_area("SQL (SELECT only)", height=160,
                                   placeholder="SELECT region, SUM(amount) AS total\nFROM db.schema.sales\nGROUP BY 1")
        limit = st.sidebar.number_input("Max rows", 100, 1_000_000, 50_000, step=10_000)
        if st.sidebar.button("Run query", type="primary", use_container_width=True):
            st.session_state["sql_to_run"] = sql
        to_run = st.session_state.get("sql_to_run", "").strip()
        if to_run:
            first = to_run.lstrip("( \n\t").split(None, 1)[0].upper()
            if first not in ("SELECT", "WITH"):
                st.sidebar.error("Only SELECT / WITH queries are allowed here.")
            else:
                df, source_label = sf_query(to_run.rstrip(";"), int(limit)), "SQL query"

    else:
        df, source_label = sample_data(), "Sample sales data"

except Exception as e:  # show loader errors nicely instead of a stack trace
    st.error(f"Couldn't load the data: {e}")
    st.stop()

if df is None or df.empty:
    st.title("Chart Builder")
    st.info("👈 Choose a data source in the sidebar to get started. "
            "Try **Sample data** to see how it works.")
    st.stop()

df = clean_types(df)
df.columns = [str(c) for c in df.columns]

# ---------------------------------------------------------------------------
# Column helpers
# ---------------------------------------------------------------------------
num_cols = df.select_dtypes(include="number").columns.tolist()
date_cols = df.select_dtypes(include=["datetime", "datetimetz"]).columns.tolist()
cat_cols = [c for c in df.columns if c not in num_cols and c not in date_cols]
all_cols = df.columns.tolist()
NONE = "— none —"


def pick(label, options, default=None, key=None, optional=False, help=None):
    opts = ([NONE] if optional else []) + list(options)
    if not opts:
        return None
    idx = opts.index(default) if default in opts else 0
    val = st.selectbox(label, opts, index=idx, key=key, help=help)
    return None if val == NONE else val


def first(*lists):
    for lst in lists:
        if lst:
            return lst[0]
    return None


# ---------------------------------------------------------------------------
# Sidebar: filters
# ---------------------------------------------------------------------------
st.sidebar.subheader("2. Filters")
filter_cols = st.sidebar.multiselect("Filter by columns", all_cols)
fdf = df
for col in filter_cols:
    s = df[col]
    if col in num_cols:
        lo, hi = float(s.min()), float(s.max())
        if lo < hi:
            r = st.sidebar.slider(col, lo, hi, (lo, hi))
            fdf = fdf[fdf[col].between(*r)]
    elif col in date_cols:
        lo, hi = s.min().date(), s.max().date()
        r = st.sidebar.date_input(col, (lo, hi), min_value=lo, max_value=hi)
        if isinstance(r, tuple) and len(r) == 2:
            fdf = fdf[fdf[col].dt.date.between(r[0], r[1])]
    else:
        values = sorted(s.dropna().astype(str).unique().tolist())
        chosen = st.sidebar.multiselect(col, values, default=values[:50] if len(values) > 50 else values)
        fdf = fdf[fdf[col].astype(str).isin(chosen)]

# ---------------------------------------------------------------------------
# Main area
# ---------------------------------------------------------------------------
st.title("Chart Builder")
st.caption(f"Source: **{source_label}** · {len(df):,} rows loaded · "
           f"{len(fdf):,} after filters · {len(all_cols)} columns")

CHARTS = {
    "Bar": "📊", "Horizontal bar": "📶", "Line": "📈", "Area": "🏔️", "Scatter": "✴️",
    "Pie": "🥧", "Donut": "🍩", "Histogram": "▥", "Box": "📦", "Heatmap": "🟥", "Treemap": "🧱",
}
AGGS = ["sum", "mean", "median", "min", "max", "count"]

settings, canvas = st.columns([1, 3], gap="large")

with settings:
    chart = st.selectbox("Chart type", list(CHARTS), format_func=lambda c: f"{CHARTS[c]}  {c}")
    cfg = {"type": chart}

    tab_data, tab_style = st.tabs(["Data", "Style"])

    with tab_data:
        if chart in ("Bar", "Horizontal bar", "Line", "Area"):
            default_x = first(date_cols, cat_cols, all_cols) if chart in ("Line", "Area") else first(cat_cols, date_cols, all_cols)
            cfg["x"] = pick("Category / X axis" if chart != "Horizontal bar" else "Category (Y axis)", all_cols, default_x)
            cfg["agg"] = st.selectbox("Aggregation", AGGS, help="'count' counts rows; no value column needed.")
            if cfg["agg"] != "count":
                cfg["y"] = st.multiselect("Values", num_cols, default=num_cols[:1])
            else:
                cfg["y"] = []
            if len(cfg["y"]) <= 1:
                cfg["color"] = pick("Split by (color)", [c for c in cat_cols if c != cfg["x"]], optional=True)
            if chart in ("Bar", "Horizontal bar"):
                cfg["barmode"] = st.radio("Bars", ["group", "stack", "relative"], horizontal=True)
            cfg["sort"] = st.selectbox("Sort", ["By category", "Value ↓", "Value ↑"],
                                       index=0 if chart in ("Line", "Area") else 1)
            cfg["top_n"] = st.number_input("Show top N categories (0 = all)", 0, 1000, 0)

        elif chart == "Scatter":
            cfg["x"] = pick("X axis", all_cols, first(num_cols))
            cfg["y"] = pick("Y axis", num_cols, num_cols[1] if len(num_cols) > 1 else first(num_cols))
            cfg["color"] = pick("Color by", all_cols, optional=True)
            cfg["size"] = pick("Size by", num_cols, optional=True)
            cfg["hover"] = st.multiselect("Extra hover info", all_cols)

        elif chart in ("Pie", "Donut"):
            cfg["x"] = pick("Slices (category)", cat_cols or all_cols, first(cat_cols))
            cfg["agg"] = st.selectbox("Aggregation", AGGS)
            cfg["y"] = [pick("Value", num_cols, first(num_cols))] if cfg["agg"] != "count" else []
            cfg["top_n"] = st.number_input("Top N slices, rest = 'Other' (0 = all)", 0, 100, 10)

        elif chart == "Histogram":
            cfg["x"] = pick("Column", all_cols, first(num_cols))
            cfg["color"] = pick("Split by (color)", cat_cols, optional=True)
            cfg["bins"] = st.slider("Bins", 5, 200, 30)

        elif chart == "Box":
            cfg["y"] = pick("Value", num_cols, first(num_cols))
            cfg["x"] = pick("Group by", cat_cols, optional=True)
            cfg["color"] = pick("Color by", cat_cols, optional=True)
            cfg["points"] = st.checkbox("Show all points", False)

        elif chart == "Heatmap":
            cfg["x"] = pick("Columns (X)", all_cols, first(cat_cols, date_cols))
            cfg["y_cat"] = pick("Rows (Y)", [c for c in all_cols if c != cfg["x"]], cat_cols[1] if len(cat_cols) > 1 else None)
            cfg["agg"] = st.selectbox("Aggregation", AGGS)
            cfg["value"] = pick("Value", num_cols, first(num_cols)) if cfg["agg"] != "count" else None

        elif chart == "Treemap":
            cfg["path"] = st.multiselect("Hierarchy (outer → inner)", cat_cols, default=cat_cols[:2])
            cfg["agg"] = st.selectbox("Aggregation", AGGS)
            cfg["value"] = pick("Size by", num_cols, first(num_cols)) if cfg["agg"] != "count" else None

    with tab_style:
        cfg["title"] = st.text_input("Title", "")
        palettes = ["Plotly", "D3", "G10", "T10", "Set2", "Pastel", "Bold", "Safe", "Vivid", "Prism"]
        cfg["palette"] = st.selectbox("Color palette", palettes)
        cfg["template"] = st.selectbox("Theme", ["plotly_white", "plotly", "simple_white", "plotly_dark", "ggplot2", "seaborn"])
        cfg["height"] = st.slider("Height (px)", 300, 1200, 520, step=20)
        cfg["labels"] = st.checkbox("Show data labels", False)
        cfg["legend"] = st.checkbox("Show legend", True)
        cfg["log_y"] = st.checkbox("Log scale (value axis)", False)
        cfg["x_title"] = st.text_input("X axis title (blank = auto)", "")
        cfg["y_title"] = st.text_input("Y axis title (blank = auto)", "")


# ---------------------------------------------------------------------------
# Figure building
# ---------------------------------------------------------------------------
def aggregate(data: pd.DataFrame, keys: list, values: list, agg: str):
    """Group by keys and aggregate values. Returns (frame, value_columns)."""
    keys = [k for k in keys if k]
    if agg == "count":
        return data.groupby(keys, dropna=False).size().reset_index(name="count"), ["count"]
    return data.groupby(keys, dropna=False)[values].agg(agg).reset_index(), values


def build_figure(data: pd.DataFrame, c: dict):
    t = c["type"]
    palette = getattr(px.colors.qualitative, c["palette"])
    common = dict(template=c["template"], height=c["height"], color_discrete_sequence=palette)

    if t in ("Bar", "Horizontal bar", "Line", "Area"):
        x, color = c["x"], c.get("color")
        if c["agg"] != "count" and not c["y"]:
            raise ValueError("Pick at least one value column.")
        agg_df, ys = aggregate(data, [x, color], c["y"], c["agg"])

        # top N categories by total of the first value
        if c.get("top_n"):
            top = agg_df.groupby(x)[ys[0]].sum().nlargest(int(c["top_n"])).index
            agg_df = agg_df[agg_df[x].isin(top)]

        if len(ys) > 1:  # several measures -> long format, colored by measure
            agg_df = agg_df.melt(id_vars=[x], value_vars=ys, var_name="measure", value_name="value")
            y, color = "value", "measure"
        else:
            y = ys[0]

        if c["sort"] == "By category":
            agg_df = agg_df.sort_values(x)
        else:
            order = agg_df.groupby(x)[y].sum().sort_values(ascending=c["sort"] == "Value ↑").index
            agg_df = agg_df.set_index(x).loc[order].reset_index()

        if t == "Bar":
            fig = px.bar(agg_df, x=x, y=y, color=color, barmode=c["barmode"], text_auto=c["labels"], **common)
        elif t == "Horizontal bar":
            fig = px.bar(agg_df, x=y, y=x, color=color, barmode=c["barmode"], orientation="h",
                         text_auto=c["labels"], **common)
            fig.update_yaxes(autorange="reversed")
        elif t == "Line":
            fig = px.line(agg_df, x=x, y=y, color=color, markers=True, **common)
        else:
            fig = px.area(agg_df, x=x, y=y, color=color, **common)
        if c["labels"] and t in ("Line", "Area"):
            fig.update_traces(text=agg_df[y], texttemplate="%{y:.3s}", textposition="top center",
                              mode="lines+markers+text")

    elif t == "Scatter":
        cols = {k for k in [c["x"], c["y"], c.get("color"), c.get("size"), *c["hover"]] if k}
        plot_df = data[list(cols)].dropna(subset=[k for k in [c["x"], c["y"], c.get("size")] if k])
        fig = px.scatter(plot_df, x=c["x"], y=c["y"], color=c.get("color"), size=c.get("size"),
                         hover_data=c["hover"] or None, **common)

    elif t in ("Pie", "Donut"):
        agg_df, ys = aggregate(data, [c["x"]], c["y"], c["agg"])
        agg_df = agg_df.sort_values(ys[0], ascending=False)
        n = int(c.get("top_n") or 0)
        if n and len(agg_df) > n:
            other = pd.DataFrame({c["x"]: ["Other"], ys[0]: [agg_df[ys[0]].iloc[n:].sum()]})
            agg_df = pd.concat([agg_df.head(n), other], ignore_index=True)
        fig = px.pie(agg_df, names=c["x"], values=ys[0], hole=0.45 if t == "Donut" else 0, **common)
        fig.update_traces(textinfo="percent+label" if c["labels"] else "percent")

    elif t == "Histogram":
        fig = px.histogram(data, x=c["x"], color=c.get("color"), nbins=c["bins"],
                           text_auto=c["labels"], barmode="overlay" if c.get("color") else "relative", **common)

    elif t == "Box":
        fig = px.box(data, x=c.get("x"), y=c["y"], color=c.get("color"),
                     points="all" if c["points"] else "outliers", **common)

    elif t == "Heatmap":
        if not c.get("y_cat"):
            raise ValueError("Heatmap needs a second column for the rows.")
        agg_df, ys = aggregate(data, [c["y_cat"], c["x"]], [c["value"]] if c.get("value") else [], c["agg"])
        grid = agg_df.pivot(index=c["y_cat"], columns=c["x"], values=ys[0])
        fig = px.imshow(grid, aspect="auto", text_auto=".3s" if c["labels"] else False,
                        color_continuous_scale="Blues", template=c["template"], height=c["height"])

    elif t == "Treemap":
        if not c["path"]:
            raise ValueError("Pick at least one hierarchy column.")
        agg_df, ys = aggregate(data, c["path"], [c["value"]] if c.get("value") else [], c["agg"])
        agg_df[c["path"]] = agg_df[c["path"]].fillna("(blank)").astype(str)
        fig = px.treemap(agg_df, path=c["path"], values=ys[0], **common)

    else:
        raise ValueError(f"Unknown chart type {t}")

    fig.update_layout(
        title=c["title"] or None,
        showlegend=c["legend"],
        margin=dict(l=10, r=10, t=60 if c["title"] else 20, b=10),
        legend_title_text="",
    )
    if c["log_y"] and t not in ("Pie", "Donut", "Heatmap", "Treemap"):
        if t == "Horizontal bar":
            fig.update_xaxes(type="log")
        else:
            fig.update_yaxes(type="log")
    if c["x_title"]:
        fig.update_xaxes(title_text=c["x_title"])
    if c["y_title"]:
        fig.update_yaxes(title_text=c["y_title"])
    return fig


with canvas:
    tab_chart, tab_data_view = st.tabs(["Chart", "Data"])

    with tab_chart:
        if fdf.empty:
            st.warning("No rows left after filters.")
        else:
            try:
                fig = build_figure(fdf, cfg)
                st.plotly_chart(fig, use_container_width=True, theme=None)

                d1, d2, d3 = st.columns(3)
                d1.download_button("⬇️ Chart (HTML)", fig.to_html(include_plotlyjs="cdn"),
                                   file_name="chart.html", mime="text/html", use_container_width=True)
                d2.download_button("⬇️ Filtered data (CSV)", fdf.to_csv(index=False),
                                   file_name="data.csv", mime="text/csv", use_container_width=True)
                d3.download_button("⬇️ Chart settings (JSON)", json.dumps(cfg, indent=2, default=str),
                                   file_name="chart_config.json", mime="application/json",
                                   use_container_width=True)
            except Exception as e:
                st.warning(f"Can't draw this chart with the current settings: {e}")

    with tab_data_view:
        st.dataframe(fdf.head(1000), use_container_width=True, hide_index=True)
        st.caption("Showing the first 1,000 rows.")
        with st.expander("Column types"):
            st.dataframe(
                pd.DataFrame({
                    "column": all_cols,
                    "type": ["number" if c in num_cols else "date" if c in date_cols else "text" for c in all_cols],
                    "non-null": [int(df[c].notna().sum()) for c in all_cols],
                    "distinct": [int(df[c].nunique()) for c in all_cols],
                }),
                hide_index=True, use_container_width=True,
            )
