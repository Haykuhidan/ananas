"""
Data backends.

Both backends expose the same small interface, so the chart code doesn't care
where the data lives:

* ``PandasBackend``    – data already in memory (uploaded CSV / JSON, sample data).
* ``SnowflakeBackend`` – a Snowflake table, view or query. Filters, grouping,
  aggregation, histogram binning, box-plot statistics and sampling all run as
  SQL in the warehouse; only the small, chart-ready result is pulled into the
  app. Nothing is ever loaded "whole".

Every method returns a pandas DataFrame whose column names are the *display*
names (what the user sees), plus ``COUNT`` for row counts.
"""

from __future__ import annotations

import datetime as _dt
import decimal
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

import numpy as np
import pandas as pd

AGGS = ["sum", "mean", "median", "min", "max", "count"]
GRAINS = ["none", "day", "week", "month", "quarter", "year"]
COUNT = "count"          # name of the row-count column in results
MAX_GROUPS = 5_000       # most groups we pull back for one chart
MAX_FILTER_VALUES = 1_000


@dataclass(frozen=True)
class Filter:
    """One filter. number: inclusive (lo, hi). date: lo <= x < hi. text: list of allowed values."""
    column: str
    kind: str
    value: tuple


@dataclass
class Result:
    data: pd.DataFrame
    truncated: bool = False     # more groups existed than MAX_GROUPS
    sampled: bool = False       # rows are a sample, not all rows
    approximate: bool = False   # statistics are approximate


def kind_of_dtype(dtype) -> str:
    if pd.api.types.is_bool_dtype(dtype):
        return "text"
    if pd.api.types.is_numeric_dtype(dtype):
        return "number"
    if pd.api.types.is_datetime64_any_dtype(dtype):
        return "date"
    return "text"


# ===========================================================================
# In-memory data
# ===========================================================================
class PandasBackend:
    is_remote = False

    def __init__(self, df: pd.DataFrame):
        self.df = df
        self.kinds = {c: kind_of_dtype(df[c].dtype) for c in df.columns}
        self.queries: list[str] = []

    # -- helpers ------------------------------------------------------------
    def _filtered(self, filters: Sequence[Filter]) -> pd.DataFrame:
        d = self.df
        for f in filters:
            s = d[f.column]
            if f.kind == "number":
                d = d[s.between(f.value[0], f.value[1])]
            elif f.kind == "date":
                d = d[(s >= f.value[0]) & (s < f.value[1])]
            else:
                d = d[s.astype(str).isin(list(f.value))]
        return d

    @staticmethod
    def _truncate_dates(d: pd.DataFrame, grain: dict) -> pd.DataFrame:
        freq = {"day": "D", "week": "W", "month": "M", "quarter": "Q", "year": "Y"}
        if not grain:
            return d
        d = d.copy()
        for col, g in grain.items():
            if g and g != "none":
                s = d[col]
                if getattr(s.dt, "tz", None) is not None:
                    s = s.dt.tz_localize(None)
                d[col] = s.dt.to_period(freq[g]).dt.start_time
        return d

    # -- interface ----------------------------------------------------------
    def row_count(self, filters=()) -> int:
        return len(self._filtered(filters))

    def preview(self, filters=(), n: int = 1000) -> pd.DataFrame:
        return self._filtered(filters).head(n)

    def column_range(self, col: str, filters=()):
        s = self._filtered(filters)[col].dropna()
        return (s.min(), s.max()) if len(s) else (None, None)

    def top_values(self, col: str, n: int = MAX_FILTER_VALUES) -> list[str]:
        return self.df[col].dropna().astype(str).value_counts().head(n).index.tolist()

    def aggregate(self, keys, values, agg, filters=(), grain=None, top=None) -> Result:
        keys = [k for k in dict.fromkeys(keys) if k]
        d = self._truncate_dates(self._filtered(filters), grain or {})
        if top:
            key, n = top
            g = d.groupby(key, dropna=False)
            score = g.size() if agg == "count" else g[values[0]].agg(agg)
            d = d[d[key].isin(score.nlargest(int(n)).index)]
        g = d.groupby(keys, dropna=False)
        if agg == "count":
            out = g.size().reset_index(name=COUNT)
        else:
            out = g[list(values)].agg(agg).reset_index()
        return Result(out.head(MAX_GROUPS), truncated=len(out) > MAX_GROUPS)

    def histogram(self, col, bins, color=None, filters=()) -> Result:
        d = self._filtered(filters)
        d = d[d[col].notna()]
        lo, hi = d[col].min(), d[col].max()
        width = (hi - lo) / bins if hi > lo else 1.0
        b = np.minimum(np.floor((d[col] - lo) / width), bins - 1).astype(int)
        keys = [b.rename("bin")] + ([d[color]] if color else [])
        out = d.groupby(keys, dropna=False).size().reset_index(name=COUNT)
        return Result(_bin_edges(out, lo, width))

    def box_stats(self, y, groups=(), filters=()) -> Result:
        groups = [g for g in dict.fromkeys(groups) if g]
        d = self._filtered(filters)
        d = d[d[y].notna()]
        g = d.groupby(groups, dropna=False)[y] if groups else d[y]

        def stats(s):
            return pd.Series({"min": s.min(), "q1": s.quantile(.25), "median": s.median(),
                              "q3": s.quantile(.75), "max": s.max(), "n": s.size})

        out = g.apply(stats).unstack().reset_index() if groups else stats(g).to_frame().T
        return Result(out)

    def sample(self, cols, n, filters=()) -> Result:
        d = self._filtered(filters)[list(dict.fromkeys(c for c in cols if c))]
        if len(d) <= n:
            return Result(d)
        return Result(d.sample(n, random_state=0), sampled=True)


def _bin_edges(out: pd.DataFrame, lo, width) -> pd.DataFrame:
    out = out.copy()
    out["bin_start"] = lo + out["bin"].astype(float) * width
    out["bin_end"] = out["bin_start"] + width
    out["bin_mid"] = out["bin_start"] + width / 2
    return out.drop(columns="bin").sort_values("bin_start")


# ===========================================================================
# Snowflake (everything pushed down)
# ===========================================================================
def _display_name(ident: str) -> str:
    if len(ident) >= 2 and ident.startswith('"') and ident.endswith('"'):
        return ident[1:-1].replace('""', '"')
    return ident


def _quote(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _coerce(df: pd.DataFrame) -> pd.DataFrame:
    """Snowflake NUMBER can arrive as Decimal and DATE as python date objects."""
    for c in df.columns:
        s = df[c]
        if s.dtype != object:
            continue
        nn = s.dropna()
        if nn.empty:
            continue
        if nn.map(lambda v: isinstance(v, decimal.Decimal)).all():
            df[c] = pd.to_numeric(s)
        elif nn.map(lambda v: isinstance(v, _dt.date)).all():
            df[c] = pd.to_datetime(s)
    return df


class SnowflakeBackend:
    is_remote = True

    def __init__(self, sp_df, run_sql: Optional[Callable[[str], pd.DataFrame]] = None):
        """
        sp_df   – a Snowpark DataFrame (session.table(...) or session.sql(...)).
        run_sql – optional cached runner ``sql -> pandas``. When given, each
                  query is executed through it, so Streamlit can cache results
                  by their SQL text.
        """
        from snowflake.snowpark import types as T

        self.base = sp_df
        self.run_sql = run_sql
        self.queries: list[str] = []
        self.ids: dict[str, str] = {}
        self.kinds: dict[str, str] = {}
        num = (T.DecimalType, T.DoubleType, T.FloatType, T.LongType, T.IntegerType, T.ShortType, T.ByteType)
        for f in sp_df.schema.fields:
            name = _display_name(f.name)
            self.ids[name] = f.name
            if isinstance(f.datatype, num):
                self.kinds[name] = "number"
            elif isinstance(f.datatype, (T.DateType, T.TimestampType)):
                self.kinds[name] = "date"
            else:
                self.kinds[name] = "text"

    # -- helpers ------------------------------------------------------------
    def col(self, name):
        from snowflake.snowpark import functions as F
        return F.col(self.ids[name])

    def _fetch(self, sp_df) -> pd.DataFrame:
        qs = sp_df.queries.get("queries", []) if self.run_sql else []
        if self.run_sql and len(qs) == 1:
            self.queries.append(qs[0])
            df = self.run_sql(qs[0])
        else:
            df = sp_df.to_pandas()
        return _coerce(df.copy())

    def _filtered(self, filters: Sequence[Filter]):
        from snowflake.snowpark import functions as F
        from snowflake.snowpark.types import StringType

        d = self.base
        for f in filters:
            c = self.col(f.column)
            if f.kind == "number":
                d = d.filter((c >= F.lit(float(f.value[0]))) & (c <= F.lit(float(f.value[1]))))
            elif f.kind == "date":
                lo, hi = (pd.Timestamp(v).to_pydatetime() for v in f.value)
                d = d.filter((c >= F.lit(lo)) & (c < F.lit(hi)))
            else:
                d = d.filter(c.cast(StringType()).isin(list(f.value)))
        return d

    def _with_grain(self, d, grain):
        """Replace date columns by their truncated value (day/week/month/...)."""
        from snowflake.snowpark import functions as F
        for name, g in (grain or {}).items():
            if g and g != "none":
                d = d.with_column(self.ids[name], F.date_trunc(g, self.col(name)))
        return d

    def _agg_expr(self, agg, value=None, alias=None):
        from snowflake.snowpark import functions as F
        if agg == "count":
            return F.count(F.lit(1)).alias(alias or _quote(COUNT))
        fn = {"sum": F.sum, "mean": F.avg, "median": F.median, "min": F.min, "max": F.max}[agg]
        return fn(self.col(value)).alias(alias or _quote(value))

    # -- interface ----------------------------------------------------------
    def row_count(self, filters=()) -> int:
        from snowflake.snowpark import functions as F
        out = self._fetch(self._filtered(filters).agg(F.count(F.lit(1)).alias('"N"')))
        return int(out.iloc[0, 0])

    def preview(self, filters=(), n: int = 1000) -> pd.DataFrame:
        return self._fetch(self._filtered(filters).limit(n))

    def column_range(self, col: str, filters=()):
        from snowflake.snowpark import functions as F
        c = self.col(col)
        out = self._fetch(self._filtered(filters).agg(F.min(c).alias('"LO"'), F.max(c).alias('"HI"')))
        lo, hi = out.iloc[0, 0], out.iloc[0, 1]
        return (None, None) if pd.isna(lo) else (lo, hi)

    def top_values(self, col: str, n: int = MAX_FILTER_VALUES) -> list[str]:
        from snowflake.snowpark import functions as F
        from snowflake.snowpark.types import StringType
        q = (self.base.filter(self.col(col).is_not_null())
             .with_column('"V"', self.col(col).cast(StringType()))
             .group_by('"V"').agg(F.count(F.lit(1)).alias('"N"'))
             .sort(F.col('"N"').desc()).limit(n))
        return self._fetch(q)["V"].astype(str).tolist()

    def aggregate(self, keys, values, agg, filters=(), grain=None, top=None) -> Result:
        from snowflake.snowpark import functions as F
        keys = [k for k in dict.fromkeys(keys) if k]
        d = self._with_grain(self._filtered(filters), grain)
        if top:
            key, n = top
            score = self._agg_expr(agg, None if agg == "count" else values[0], alias='"_SCORE"')
            ranked = (d.group_by(self.ids[key]).agg(score)
                      .sort(F.col('"_SCORE"').desc_nulls_last()).limit(int(n)))
            top_keys = self._fetch(ranked)[key].dropna().tolist()
            if not top_keys:
                return Result(pd.DataFrame(columns=keys + ([COUNT] if agg == "count" else list(values))))
            d = d.filter(self.col(key).isin([_to_py(v) for v in top_keys]))
        exprs = [self._agg_expr(agg)] if agg == "count" else [self._agg_expr(agg, v) for v in values]
        q = d.group_by([self.ids[k] for k in keys]).agg(exprs).limit(MAX_GROUPS + 1)
        out = self._fetch(q)
        return Result(out.head(MAX_GROUPS), truncated=len(out) > MAX_GROUPS)

    def histogram(self, col, bins, color=None, filters=()) -> Result:
        from snowflake.snowpark import functions as F
        lo, hi = self.column_range(col, filters)
        if lo is None:
            return Result(pd.DataFrame(columns=["bin_start", "bin_end", "bin_mid", COUNT]))
        lo, hi = float(lo), float(hi)
        width = (hi - lo) / bins if hi > lo else 1.0
        c = self.col(col)
        b = F.least(F.floor((c - F.lit(lo)) / F.lit(width)), F.lit(bins - 1))
        keys = ['"bin"'] + ([self.ids[color]] if color else [])
        q = (self._filtered(filters).filter(c.is_not_null()).with_column('"bin"', b)
             .group_by(keys).agg(F.count(F.lit(1)).alias(_quote(COUNT))))
        return Result(_bin_edges(self._fetch(q), lo, width))

    def box_stats(self, y, groups=(), filters=()) -> Result:
        from snowflake.snowpark import functions as F
        groups = [g for g in dict.fromkeys(groups) if g]
        c = self.col(y)
        stats = [F.min(c).alias('"min"'), F.approx_percentile(c, 0.25).alias('"q1"'),
                 F.median(c).alias('"median"'), F.approx_percentile(c, 0.75).alias('"q3"'),
                 F.max(c).alias('"max"'), F.count(c).alias('"n"')]
        d = self._filtered(filters).filter(c.is_not_null())
        q = d.group_by([self.ids[g] for g in groups]).agg(stats) if groups else d.agg(stats)
        return Result(self._fetch(q.limit(MAX_GROUPS)), approximate=True)

    def sample(self, cols, n, filters=()) -> Result:
        cols = list(dict.fromkeys(c for c in cols if c))
        d = self._filtered(filters).select([self.ids[c] for c in cols])
        total = self.row_count(filters)
        if total <= n:
            return Result(self._fetch(d))
        return Result(self._fetch(d.sample(n=int(n))), sampled=True)


def _to_py(v):
    """numpy / pandas scalars -> plain python, for use as SQL literals."""
    if isinstance(v, pd.Timestamp):
        return v.to_pydatetime()
    if isinstance(v, np.generic):
        return v.item()
    return v
