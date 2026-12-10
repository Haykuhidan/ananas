"""
Chart Builder — Streamlit in Snowflake app

Users load data from:
  * an uploaded CSV file
  * an uploaded JSON file (array of records, nested objects, or NDJSON)
  * a Snowflake table / view (browse DB -> schema -> table)
  * a custom SQL query
  * a built-in sample dataset (for demos)

…then pick a chart type, map columns, filter, style and export.

For Snowflake sources nothing is downloaded up front: filters, grouping and
aggregation run in the warehouse and only the chart-ready result comes back
(see backends.py).
"""

import json

import pandas as pd
import streamlit as st

from backends import AGGS, GRAINS, MAX_FILTER_VALUES, Filter, PandasBackend, SnowflakeBackend
from charts import CHARTS, PALETTES, THEMES, build_chart
from loaders import SEPARATORS, clean_types, json_to_df, load_csv, parse_json, record_paths, sample_data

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


@st.cache_data(ttl=600, show_spinner="Querying Snowflake…")
def run_sql(sql: str) -> pd.DataFrame:
    """Every query the app sends goes through here, cached by its SQL text."""
    return session.sql(sql).to_pandas()


# ---------------------------------------------------------------------------
# Cached file parsing (re-runs on every widget change otherwise)
# ---------------------------------------------------------------------------
@st.cache_data(show_spinner="Reading file…")
def read_csv(raw: bytes, sep: str, enc: str) -> pd.DataFrame:
    return clean_types(load_csv(raw, sep, enc))


@st.cache_data(show_spinner="Reading file…")
def read_json(raw: bytes):
    return parse_json(raw)


@st.cache_data(show_spinner=False)
def json_frame(raw: bytes, path):
    return clean_types(json_to_df(read_json(raw), path))


@st.cache_data(show_spinner=False)
def demo_frame():
    return clean_types(sample_data())


# ---------------------------------------------------------------------------
# Sidebar: data source
# ---------------------------------------------------------------------------
st.sidebar.title("📊 Chart Builder")
st.sidebar.subheader("1. Data source")

sources = ["Upload CSV", "Upload JSON", "Snowflake table", "SQL query", "Sample data"]
if session is None:
    sources = [s for s in sources if not s.startswith(("Snowflake", "SQL"))]
source = st.sidebar.radio("Load data from", sources, label_visibility="collapsed")

be = None
source_label = ""

try:
    if source == "Upload CSV":
        f = st.sidebar.file_uploader("CSV file", type=["csv", "txt", "tsv"])
        c1, c2 = st.sidebar.columns(2)
        sep = c1.selectbox("Delimiter", list(SEPARATORS))
        enc = c2.selectbox("Encoding", ["utf-8", "utf-8-sig", "latin-1", "cp1252"])
        if f:
            be, source_label = PandasBackend(read_csv(f.getvalue(), sep, enc)), f.name

    elif source == "Upload JSON":
        f = st.sidebar.file_uploader("JSON file", type=["json", "ndjson", "jsonl"])
        if f:
            paths = record_paths(read_json(f.getvalue()))
            path = st.sidebar.selectbox("Records are under key", paths) if paths else None
            be, source_label = PandasBackend(json_frame(f.getvalue(), path)), f.name

    elif source == "Snowflake table":
        db = st.sidebar.selectbox("Database", sf_list("databases"), index=None, placeholder="Choose…")
        sch = st.sidebar.selectbox("Schema", sf_list("schemas", db) if db else [], index=None, placeholder="Choose…")
        tbl = st.sidebar.selectbox("Table / view", sf_list("tables", db, sch) if sch else [], index=None, placeholder="Choose…")
        if db and sch and tbl:
            fqn = f"{quote_ident(db)}.{quote_ident(sch)}.{quote_ident(tbl)}"
            be, source_label = SnowflakeBackend(session.table(fqn), run_sql), f"{db}.{sch}.{tbl}"

    elif source == "SQL query":
        sql = st.sidebar.text_area("SQL (SELECT only)", height=160,
                                   placeholder="SELECT o.*, c.segment\nFROM db.schema.orders o\nJOIN db.schema.customers c USING (customer_id)")
        if st.sidebar.button("Run query", type="primary", use_container_width=True):
            st.session_state["sql_to_run"] = sql
        to_run = st.session_state.get("sql_to_run", "").strip().rstrip(";")
        if to_run:
            first = to_run.lstrip("( \n\t").split(None, 1)[0].upper()
            if first not in ("SELECT", "WITH"):
                st.sidebar.error("Only SELECT / WITH queries are allowed here.")
            else:
                be, source_label = SnowflakeBackend(session.sql(to_run), run_sql), "SQL query"

    else:
        be, source_label = PandasBackend(demo_frame()), "Sample sales data"

except Exception as e:  # show loader errors nicely instead of a stack trace
    st.error(f"Couldn't load the data: {e}")
    st.stop()

if be is None:
    st.title("Chart Builder")
    st.info("👈 Choose a data source in the sidebar to get started. "
            "Try **Sample data** to see how it works.")
    st.stop()

# ---------------------------------------------------------------------------
# Column helpers
# ---------------------------------------------------------------------------
all_cols = list(be.kinds)
num_cols = [c for c, k in be.kinds.items() if k == "number"]
date_cols = [c for c, k in be.kinds.items() if k == "date"]
cat_cols = [c for c, k in be.kinds.items() if k == "text"]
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


def grain_picker(col):
    """Date grouping, shown only when the chosen column is a date."""
    if col in date_cols:
        return st.selectbox("Group dates by", GRAINS, index=GRAINS.index("month"),
                            format_func=lambda g: "— exact value —" if g == "none" else g)
    return "none"


# ---------------------------------------------------------------------------
# Sidebar: filters (evaluated by the backend — in SQL for Snowflake sources)
# ---------------------------------------------------------------------------
st.sidebar.subheader("2. Filters")
filters: list[Filter] = []
try:
    for col in st.sidebar.multiselect("Filter by columns", all_cols):
        kind = be.kinds[col]
        if kind == "number":
            lo, hi = be.column_range(col)
            if lo is not None and lo < hi:
                lo, hi = float(lo), float(hi)
                r = st.sidebar.slider(col, lo, hi, (lo, hi))
                if r != (lo, hi):
                    filters.append(Filter(col, "number", r))
        elif kind == "date":
            lo, hi = be.column_range(col)
            if lo is not None:
                lo, hi = pd.Timestamp(lo).date(), pd.Timestamp(hi).date()
                r = st.sidebar.date_input(col, (lo, hi), min_value=lo, max_value=hi)
                if isinstance(r, tuple) and len(r) == 2 and r != (lo, hi):
                    filters.append(Filter(col, "date", (pd.Timestamp(r[0]), pd.Timestamp(r[1]) + pd.Timedelta(days=1))))
        else:
            values = be.top_values(col)
            chosen = st.sidebar.multiselect(
                col, values, placeholder="All values",
                help=f"Lists up to the {MAX_FILTER_VALUES:,} most common values." if len(values) >= MAX_FILTER_VALUES else None)
            if chosen:
                filters.append(Filter(col, "text", tuple(chosen)))
except Exception as e:
    st.sidebar.error(f"Filter error: {e}")

# ---------------------------------------------------------------------------
# Main area
# ---------------------------------------------------------------------------
st.title("Chart Builder")
try:
    total = be.row_count()
    shown = be.row_count(filters) if filters else total
except Exception as e:
    st.error(f"Couldn't read the data: {e}")
    st.stop()

where = "⚡ computed in Snowflake" if be.is_remote else "in memory"
st.caption(f"Source: **{source_label}** · {total:,} rows · {shown:,} after filters · "
           f"{len(all_cols)} columns · {where}")

settings, canvas = st.columns([1, 3], gap="large")

with settings:
    chart = st.selectbox("Chart type", list(CHARTS), format_func=lambda c: f"{CHARTS[c]}  {c}")
    cfg = {"type": chart}

    tab_data, tab_style = st.tabs(["Data", "Style"])

    with tab_data:
        if chart in ("Bar", "Horizontal bar", "Line", "Area"):
            default_x = first(date_cols, cat_cols, all_cols) if chart in ("Line", "Area") else first(cat_cols, date_cols, all_cols)
            cfg["x"] = pick("Category / X axis" if chart != "Horizontal bar" else "Category (Y axis)", all_cols, default_x)
            cfg["grain"] = grain_picker(cfg["x"])
            cfg["agg"] = st.selectbox("Aggregation", AGGS, help="'count' counts rows; no value column needed.")
            cfg["y"] = st.multiselect("Values", num_cols, default=num_cols[:1]) if cfg["agg"] != "count" else []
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
            cfg["max_points"] = st.select_slider("Max points", [1_000, 2_000, 5_000, 10_000, 20_000, 50_000], 5_000,
                                                 help="Bigger data is randomly sampled down to this many points.")

        elif chart in ("Pie", "Donut"):
            cfg["x"] = pick("Slices (category)", cat_cols + date_cols or all_cols, first(cat_cols))
            cfg["grain"] = grain_picker(cfg["x"])
            cfg["agg"] = st.selectbox("Aggregation", AGGS)
            cfg["y"] = [pick("Value", num_cols, first(num_cols))] if cfg["agg"] != "count" else []
            cfg["top_n"] = st.number_input("Top N slices, rest = 'Other' (0 = all)", 0, 100, 10)

        elif chart == "Histogram":
            cfg["x"] = pick("Column", all_cols, first(num_cols))
            cfg["grain"] = grain_picker(cfg["x"])
            cfg["color"] = pick("Split by (color)", [c for c in cat_cols if c != cfg["x"]], optional=True)
            if cfg["x"] in num_cols:
                cfg["bins"] = st.slider("Bins", 5, 200, 30)

        elif chart == "Box":
            cfg["y"] = pick("Value", num_cols, first(num_cols))
            cfg["x"] = pick("Group by", cat_cols, optional=True)
            cfg["color"] = pick("Color by", [c for c in cat_cols if c != cfg["x"]], optional=True)
            cfg["points"] = st.checkbox("Show individual points (sampled)", False)
            if cfg["points"]:
                cfg["max_points"] = st.select_slider("Max points", [1_000, 2_000, 5_000, 10_000, 20_000], 5_000)

        elif chart == "Heatmap":
            cfg["x"] = pick("Columns (X)", all_cols, first(cat_cols, date_cols))
            cfg["grain"] = grain_picker(cfg["x"])
            cfg["y_cat"] = pick("Rows (Y)", [c for c in all_cols if c != cfg["x"]], cat_cols[1] if len(cat_cols) > 1 else None)
            cfg["agg"] = st.selectbox("Aggregation", AGGS)
            cfg["value"] = pick("Value", num_cols, first(num_cols)) if cfg["agg"] != "count" else None

        elif chart == "Treemap":
            cfg["path"] = st.multiselect("Hierarchy (outer → inner)", cat_cols, default=cat_cols[:2])
            cfg["agg"] = st.selectbox("Aggregation", AGGS)
            cfg["value"] = pick("Size by", num_cols, first(num_cols)) if cfg["agg"] != "count" else None

    with tab_style:
        cfg["title"] = st.text_input("Title", "")
        cfg["palette"] = st.selectbox("Color palette", PALETTES)
        cfg["template"] = st.selectbox("Theme", THEMES)
        cfg["height"] = st.slider("Height (px)", 300, 1200, 520, step=20)
        cfg["labels"] = st.checkbox("Show data labels", False)
        cfg["legend"] = st.checkbox("Show legend", True)
        cfg["log_y"] = st.checkbox("Log scale (value axis)", False)
        cfg["x_title"] = st.text_input("X axis title (blank = auto)", "")
        cfg["y_title"] = st.text_input("Y axis title (blank = auto)", "")


with canvas:
    tab_chart, tab_data_view = st.tabs(["Chart", "Data"])

    with tab_chart:
        if shown == 0:
            st.warning("No rows left after filters.")
        else:
            try:
                result = build_chart(be, cfg, filters)
                st.plotly_chart(result.fig, use_container_width=True, theme=None)
                for note in result.notes:
                    st.caption(f"ℹ️ {note}")

                d1, d2, d3 = st.columns(3)
                d1.download_button("⬇️ Chart (HTML)", result.fig.to_html(include_plotlyjs="cdn"),
                                   file_name="chart.html", mime="text/html", use_container_width=True)
                d2.download_button("⬇️ Chart data (CSV)", result.data.to_csv(index=False),
                                   file_name="chart_data.csv", mime="text/csv", use_container_width=True)
                d3.download_button("⬇️ Chart settings (JSON)",
                                   json.dumps({"chart": cfg, "filters": [f.__dict__ for f in filters]},
                                              indent=2, default=str),
                                   file_name="chart_config.json", mime="application/json",
                                   use_container_width=True)
            except Exception as e:
                st.warning(f"Can't draw this chart with the current settings: {e}")

    with tab_data_view:
        try:
            st.dataframe(be.preview(filters, 1000), use_container_width=True, hide_index=True)
            st.caption("Showing the first 1,000 rows" + (" (after filters)." if filters else "."))
        except Exception as e:
            st.warning(f"Couldn't load a preview: {e}")
        with st.expander("Column types"):
            st.dataframe(pd.DataFrame({"column": all_cols, "type": [be.kinds[c] for c in all_cols]}),
                         hide_index=True, use_container_width=True)
        if be.is_remote and be.queries:
            with st.expander(f"SQL sent to Snowflake ({len(be.queries)} queries)"):
                for q in be.queries:
                    st.code(q, language="sql")
