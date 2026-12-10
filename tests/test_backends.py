"""
Both backends must give the same answers.

The Snowflake backend runs against Snowpark's local-testing emulator, so no
Snowflake account is needed. A few SQL functions are not implemented in the
emulator; those checks are skipped there (they work in real Snowflake).
"""

import numpy as np
import pandas as pd
import pytest

from backends import COUNT, Filter, PandasBackend, SnowflakeBackend


@pytest.fixture(scope="module")
def pdf():
    rng = np.random.default_rng(1)
    n = 300
    return pd.DataFrame({
        "REGION": rng.choice(list("NSEW"), n),
        "PRODUCT": rng.choice(["Basic", "Pro"], n),
        "UNITS": rng.integers(1, 100, n),
        "REVENUE": rng.uniform(1, 1000, n),
        "DAY": pd.date_range("2025-01-01", periods=n, freq="D"),
    })


def _patch_emulator():
    """Stand-ins for SQL functions the local emulator doesn't implement."""
    from snowflake.snowpark import functions as F
    from snowflake.snowpark.mock import ColumnEmulator, ColumnType, patch
    from snowflake.snowpark.types import DoubleType

    @patch(F.floor)
    def _floor(col: ColumnEmulator):
        out = ColumnEmulator(np.floor(col.astype(float)))
        out.sf_type = ColumnType(DoubleType(), True)
        return out

    @patch(F.approx_percentile)
    def _approx_percentile(col: ColumnEmulator, percentile: float):
        out = ColumnEmulator([col.astype(float).quantile(percentile)])
        out.sf_type = ColumnType(DoubleType(), True)
        return out


@pytest.fixture(scope="module")
def session():
    snowpark = pytest.importorskip("snowflake.snowpark")
    _patch_emulator()
    s = snowpark.Session.builder.config("local_testing", True).create()
    yield s
    s.close()


@pytest.fixture(scope="module")
def backends(pdf, session):
    return PandasBackend(pdf), SnowflakeBackend(session.create_dataframe(pdf))


def both(backends, fn):
    pb, sb = backends
    expected = fn(pb)
    try:
        actual = fn(sb)
    except NotImplementedError as e:  # emulator gap, not a Snowflake gap
        pytest.skip(f"Snowpark local testing: {e}")
    return expected, actual


def frame(df, sort):
    return df.sort_values(sort).reset_index(drop=True)


def test_kinds(backends):
    pb, sb = backends
    assert pb.kinds == sb.kinds == {
        "REGION": "text", "PRODUCT": "text", "UNITS": "number", "REVENUE": "number", "DAY": "date"}


FILTERS = [
    [],
    [Filter("REGION", "text", ("N", "S"))],
    [Filter("UNITS", "number", (10, 50))],
    [Filter("DAY", "date", (pd.Timestamp("2025-02-01"), pd.Timestamp("2025-03-01")))],
    [Filter("REGION", "text", ("E",)), Filter("UNITS", "number", (20, 80))],
]


@pytest.mark.parametrize("filters", FILTERS)
def test_row_count(backends, filters):
    e, a = both(backends, lambda b: b.row_count(filters))
    assert e == a


def test_range_and_values(backends):
    e, a = both(backends, lambda b: b.column_range("UNITS"))
    assert e == a
    e, a = both(backends, lambda b: sorted(b.top_values("REGION")))
    assert e == a


@pytest.mark.parametrize("agg", ["sum", "mean", "min", "max", "count", "median"])
def test_aggregate(backends, agg):
    # (the emulator's MEDIAN truncates integers; real Snowflake doesn't)
    vals = [] if agg == "count" else ["REVENUE"] if agg == "median" else ["REVENUE", "UNITS"]
    e, a = both(backends, lambda b: b.aggregate(["REGION", "PRODUCT"], vals, agg).data)
    pd.testing.assert_frame_equal(frame(e, ["REGION", "PRODUCT"]), frame(a, ["REGION", "PRODUCT"]),
                                  check_dtype=False)


@pytest.mark.parametrize("grain", ["day", "week", "month", "quarter", "year"])
def test_date_grain(backends, grain):
    e, a = both(backends, lambda b: b.aggregate(["DAY"], ["UNITS"], "sum", grain={"DAY": grain}).data)
    pd.testing.assert_frame_equal(frame(e, "DAY"), frame(a, "DAY"), check_dtype=False)


def test_top_n(backends):
    e, a = both(backends, lambda b: b.aggregate(["REGION", "PRODUCT"], ["UNITS"], "sum",
                                                 top=("REGION", 2)).data)
    assert e["REGION"].nunique() == 2
    pd.testing.assert_frame_equal(frame(e, ["REGION", "PRODUCT"]), frame(a, ["REGION", "PRODUCT"]),
                                  check_dtype=False)


def test_aggregate_with_filters(backends):
    f = FILTERS[4]
    e, a = both(backends, lambda b: b.aggregate(["PRODUCT"], ["REVENUE"], "sum", filters=f).data)
    pd.testing.assert_frame_equal(frame(e, "PRODUCT"), frame(a, "PRODUCT"), check_dtype=False)


def test_histogram(backends):
    e, a = both(backends, lambda b: b.histogram("UNITS", 10, color="PRODUCT").data)
    cols = ["bin_start", "PRODUCT", COUNT]
    assert e[COUNT].sum() == 300
    pd.testing.assert_frame_equal(frame(e[cols], ["bin_start", "PRODUCT"]),
                                  frame(a[cols], ["bin_start", "PRODUCT"]), check_dtype=False)


def test_box_stats(backends):
    e, a = both(backends, lambda b: b.box_stats("UNITS", ["REGION"]).data)
    e, a = frame(e, "REGION"), frame(a, "REGION")
    for c in ["min", "max", "n"]:
        assert (e[c].astype(float) == a[c].astype(float)).all()


def test_sample(backends):
    e, a = both(backends, lambda b: b.sample(["UNITS", "REGION"], 50))
    assert len(e.data) == len(a.data) == 50 and e.sampled and a.sampled
    e, a = both(backends, lambda b: b.sample(["UNITS"], 10_000))
    assert len(e.data) == len(a.data) == 300 and not e.sampled and not a.sampled
