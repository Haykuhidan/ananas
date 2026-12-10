"""Loading uploaded files and the sample dataset into pandas."""

from __future__ import annotations

import io
import json

import numpy as np
import pandas as pd

SEPARATORS = {"Auto-detect": None, "Comma (,)": ",", "Semicolon (;)": ";", "Tab": "\t", "Pipe (|)": "|"}


def load_csv(raw: bytes, sep: str = "Auto-detect", encoding: str = "utf-8") -> pd.DataFrame:
    return pd.read_csv(io.BytesIO(raw), sep=SEPARATORS[sep], engine="python", encoding=encoding)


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
    rows = []
    for m in months:
        for r in ["North", "South", "East", "West"]:
            for p, price in {"Basic": 20, "Pro": 55, "Enterprise": 140}.items():
                units = int(rng.integers(20, 200))
                rows.append({"MONTH": m, "REGION": r, "PRODUCT": p, "UNITS": units,
                             "REVENUE": round(units * price * rng.uniform(0.85, 1.15), 2),
                             "SATISFACTION": round(rng.uniform(2.5, 5.0), 1)})
    return pd.DataFrame(rows)


def clean_types(df: pd.DataFrame) -> pd.DataFrame:
    """Make text columns that really hold numbers or dates usable as such."""
    df = df.copy()
    df.columns = [str(c) for c in df.columns]
    for col in df.columns:
        s = df[col]
        if not (pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s)):
            continue
        non_null = s.dropna()
        if non_null.empty:
            continue
        if pd.to_numeric(non_null, errors="coerce").notna().mean() >= 0.95:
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
        # lists / dicts (un-normalised JSON) -> string so they can be grouped
        if non_null.map(lambda v: isinstance(v, (list, dict))).any():
            df[col] = s.map(lambda v: json.dumps(v) if isinstance(v, (list, dict)) else v)
    return df
