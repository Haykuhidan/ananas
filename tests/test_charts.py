"""Every chart type must draw on both backends, from the same config."""

import pytest
from streamlit.testing.v1 import AppTest

from backends import PandasBackend, SnowflakeBackend
from charts import CHARTS, build_chart
from loaders import clean_types, sample_data

from test_backends import _patch_emulator

BASE = dict(palette="Plotly", template="plotly_white", height=400, labels=True, legend=True)

CONFIGS = {
    "Bar": dict(x="REGION", y=["REVENUE"], agg="sum", color="PRODUCT", barmode="stack", sort="Value ↓", top_n=3),
    "Horizontal bar": dict(x="PRODUCT", y=["REVENUE", "UNITS"], agg="mean", sort="Value ↑"),
    "Line": dict(x="MONTH", grain="quarter", y=["REVENUE"], agg="sum", color="REGION", sort="By category"),
    "Area": dict(x="MONTH", grain="month", y=[], agg="count", sort="By category"),
    "Scatter": dict(x="UNITS", y="REVENUE", color="REGION", size="SATISFACTION", hover=["PRODUCT"], max_points=100),
    "Pie": dict(x="REGION", y=["REVENUE"], agg="sum", top_n=2),
    "Donut": dict(x="PRODUCT", y=[], agg="count"),
    "Histogram": dict(x="REVENUE", bins=20, color="PRODUCT"),
    "Box": dict(y="REVENUE", x="REGION", color="PRODUCT"),
    "Heatmap": dict(x="MONTH", grain="quarter", y_cat="REGION", agg="sum", value="UNITS"),
    "Treemap": dict(path=["REGION", "PRODUCT"], agg="sum", value="REVENUE"),
}


@pytest.fixture(scope="module")
def data():
    return clean_types(sample_data())


@pytest.fixture(scope="module", params=["pandas", "snowflake"])
def backend(request, data):
    if request.param == "pandas":
        return PandasBackend(data)
    snowpark = pytest.importorskip("snowflake.snowpark")
    _patch_emulator()
    s = snowpark.Session.builder.config("local_testing", True).create()
    return SnowflakeBackend(s.create_dataframe(data))


def test_every_chart_type_has_a_config():
    assert set(CONFIGS) == set(CHARTS)


@pytest.mark.parametrize("chart", list(CHARTS))
def test_chart_draws(backend, chart):
    res = build_chart(backend, {"type": chart, **BASE, **CONFIGS[chart]})
    assert res.fig.data, "figure has no traces"
    assert len(res.data) > 0


def test_box_points_uses_sample(backend):
    res = build_chart(backend, {"type": "Box", **BASE, "y": "UNITS", "x": "REGION", "points": True, "max_points": 50})
    assert len(res.data) == 50 and any("sample" in n for n in res.notes)


def test_app_smoke():
    at = AppTest.from_file("../streamlit_app.py", default_timeout=60).run()
    at.sidebar.radio[0].set_value("Sample data").run()
    assert not at.exception
    for chart in CHARTS:
        at.selectbox[0].set_value(chart).run()
        assert not at.exception, chart
        assert not at.warning, f"{chart}: {[w.value for w in at.warning]}"
