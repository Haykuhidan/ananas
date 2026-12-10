"""
Turn a chart config into a Plotly figure.

All heavy work (filtering, grouping, binning, statistics, sampling) is asked of
the backend; this module only receives small results and draws them.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from backends import COUNT, MAX_GROUPS

CHARTS = {
    "Bar": "📊", "Horizontal bar": "📶", "Line": "📈", "Area": "🏔️", "Scatter": "✴️",
    "Pie": "🥧", "Donut": "🍩", "Histogram": "▥", "Box": "📦", "Heatmap": "🟥", "Treemap": "🧱",
}
PALETTES = ["Plotly", "D3", "G10", "T10", "Set2", "Pastel", "Bold", "Safe", "Vivid", "Prism"]
THEMES = ["plotly_white", "plotly", "simple_white", "plotly_dark", "ggplot2", "seaborn"]


@dataclass
class Chart:
    fig: go.Figure
    data: pd.DataFrame                       # exactly what was plotted
    notes: list[str] = field(default_factory=list)


def _notes(res, notes):
    if res.truncated:
        notes.append(f"Only the first {MAX_GROUPS:,} groups are shown. Use **Top N** or filters to narrow it down.")
    if res.sampled:
        notes.append(f"Drawn from a random sample of {len(res.data):,} rows.")
    if res.approximate:
        notes.append("Quartiles are approximate (computed in Snowflake with APPROX_PERCENTILE).")


def build_chart(be, c: dict, filters=()) -> Chart:
    t = c["type"]
    notes: list[str] = []
    palette = getattr(px.colors.qualitative, c.get("palette", "Plotly"))
    common = dict(template=c.get("template", "plotly_white"), height=c.get("height", 520),
                  color_discrete_sequence=palette)
    grain = {c["x"]: c["grain"]} if c.get("x") and c.get("grain", "none") != "none" else {}
    labels = c.get("labels", False)

    if t in ("Bar", "Horizontal bar", "Line", "Area"):
        x, color, agg = c["x"], c.get("color"), c["agg"]
        if agg != "count" and not c["y"]:
            raise ValueError("Pick at least one value column.")
        top = (x, int(c["top_n"])) if c.get("top_n") else None
        res = be.aggregate([x, color], c["y"], agg, filters, grain, top)
        _notes(res, notes)
        data = res.data
        ys = [COUNT] if agg == "count" else list(c["y"])

        if len(ys) > 1:  # several measures -> long format, colored by measure
            data = data.melt(id_vars=[x], value_vars=ys, var_name="measure", value_name="value")
            y, color = "value", "measure"
        else:
            y = ys[0]

        if c.get("sort", "By category") == "By category":
            data = data.sort_values(x)
        else:
            order = data.groupby(x, dropna=False)[y].sum().sort_values(ascending=c["sort"] == "Value ↑").index
            data = data.set_index(x).loc[order].reset_index()

        barmode = c.get("barmode", "group")
        if t == "Bar":
            fig = px.bar(data, x=x, y=y, color=color, barmode=barmode, text_auto=labels, **common)
        elif t == "Horizontal bar":
            fig = px.bar(data, x=y, y=x, color=color, barmode=barmode, orientation="h", text_auto=labels, **common)
            fig.update_yaxes(autorange="reversed")
        elif t == "Line":
            fig = px.line(data, x=x, y=y, color=color, markers=True, **common)
        else:
            fig = px.area(data, x=x, y=y, color=color, **common)
        if labels and t in ("Line", "Area"):
            fig.update_traces(texttemplate="%{y:.3s}", textposition="top center", mode="lines+markers+text")

    elif t == "Scatter":
        cols = [c["x"], c["y"], c.get("color"), c.get("size"), *c.get("hover", [])]
        res = be.sample(cols, c.get("max_points", 5000), filters)
        _notes(res, notes)
        data = res.data.dropna(subset=[k for k in (c["x"], c["y"], c.get("size")) if k])
        fig = px.scatter(data, x=c["x"], y=c["y"], color=c.get("color"), size=c.get("size"),
                         hover_data=c.get("hover") or None, **common)

    elif t in ("Pie", "Donut"):
        res = be.aggregate([c["x"]], c["y"], c["agg"], filters, grain)
        _notes(res, notes)
        val = COUNT if c["agg"] == "count" else c["y"][0]
        data = res.data.sort_values(val, ascending=False)
        n = int(c.get("top_n") or 0)
        if n and len(data) > n:
            other = pd.DataFrame({c["x"]: ["Other"], val: [data[val].iloc[n:].sum()]})
            data = pd.concat([data.head(n), other], ignore_index=True)
        data[c["x"]] = data[c["x"]].astype(str)
        fig = px.pie(data, names=c["x"], values=val, hole=0.45 if t == "Donut" else 0, **common)
        fig.update_traces(textinfo="percent+label" if labels else "percent")

    elif t == "Histogram":
        x, color = c["x"], c.get("color")
        if be.kinds.get(x) == "number":
            res = be.histogram(x, c.get("bins", 30), color, filters)
            data = res.data
            width = float(data["bin_end"].iloc[0] - data["bin_start"].iloc[0]) if len(data) else 1
            fig = px.bar(data, x="bin_mid", y=COUNT, color=color, barmode="stack", text_auto=labels,
                         hover_data={"bin_start": ":.4g", "bin_end": ":.4g", "bin_mid": False}, **common)
            fig.update_traces(width=width)
            fig.update_layout(bargap=0.02)
            fig.update_xaxes(title_text=x)
        else:  # text / date column -> count per value
            res = be.aggregate([x, color], [], "count", filters, grain)
            data = res.data.sort_values(x)
            fig = px.bar(data, x=x, y=COUNT, color=color, barmode="stack", text_auto=labels, **common)
        _notes(res, notes)

    elif t == "Box":
        y, x, color = c["y"], c.get("x"), c.get("color")
        if c.get("points"):
            res = be.sample([y, x, color], c.get("max_points", 5000), filters)
            data = res.data
            fig = px.box(data, x=x, y=y, color=color, points="all", **common)
        else:
            groups = [g for g in (x, color) if g]
            res = be.box_stats(y, groups, filters)
            data = res.data
            fig = go.Figure()
            series = data.groupby(color, dropna=False) if color else [(None, data)]
            for i, (name, d) in enumerate(series):
                fig.add_trace(go.Box(
                    x=d[x].astype(str) if x else None, name=str(name) if color else y,
                    q1=d["q1"], median=d["median"], q3=d["q3"],
                    lowerfence=d["min"], upperfence=d["max"],
                    marker_color=palette[i % len(palette)], boxpoints=False,
                ))
            fig.update_layout(template=common["template"], height=common["height"],
                              boxmode="group" if color and x else "overlay",
                              yaxis_title=y, xaxis_title=x or "")
            notes.append("Whiskers show the minimum and maximum.")
        _notes(res, notes)

    elif t == "Heatmap":
        if not c.get("y_cat"):
            raise ValueError("Heatmap needs a second column for the rows.")
        vals = [c["value"]] if c.get("value") else []
        res = be.aggregate([c["y_cat"], c["x"]], vals, c["agg"], filters, grain)
        _notes(res, notes)
        data = res.data
        val = COUNT if c["agg"] == "count" else c["value"]
        grid = data.pivot_table(index=c["y_cat"], columns=c["x"], values=val, aggfunc="first")
        fig = px.imshow(grid, aspect="auto", text_auto=".3s" if labels else False,
                        color_continuous_scale="Blues", template=common["template"], height=common["height"])

    elif t == "Treemap":
        if not c.get("path"):
            raise ValueError("Pick at least one hierarchy column.")
        vals = [c["value"]] if c.get("value") else []
        res = be.aggregate(c["path"], vals, c["agg"], filters)
        _notes(res, notes)
        data = res.data
        data[c["path"]] = data[c["path"]].astype("object").fillna("(blank)").astype(str)
        val = COUNT if c["agg"] == "count" else c["value"]
        fig = px.treemap(data, path=c["path"], values=val, **common)

    else:
        raise ValueError(f"Unknown chart type {t}")

    _style(fig, c, t)
    return Chart(fig, data, notes)


def _style(fig, c, t):
    fig.update_layout(
        title=c.get("title") or None,
        showlegend=c.get("legend", True),
        margin=dict(l=10, r=10, t=60 if c.get("title") else 20, b=10),
        legend_title_text="",
    )
    if c.get("log_y") and t not in ("Pie", "Donut", "Heatmap", "Treemap"):
        (fig.update_xaxes if t == "Horizontal bar" else fig.update_yaxes)(type="log")
    if c.get("x_title"):
        fig.update_xaxes(title_text=c["x_title"])
    if c.get("y_title"):
        fig.update_yaxes(title_text=c["y_title"])
