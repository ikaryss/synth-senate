"""Reusable data checks. Builds call these and fail on the first problem.

Every function raises CheckFailed with a short description and a few examples.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

import pandas as pd


class CheckFailed(Exception):
    pass


def _fail(table: str, what: str, examples: Iterable) -> None:
    examples = list(examples)[:5]
    raise CheckFailed(f"{table}: {what}; examples: {examples}")


def unique(df: pd.DataFrame, key: list[str], table: str) -> None:
    dup = df[df.duplicated(key, keep=False)]
    if len(dup):
        _fail(table, f"{len(dup)} rows with duplicate key {key}", dup[key].to_dict("records"))


def not_null(df: pd.DataFrame, columns: list[str], table: str) -> None:
    for col in columns:
        bad = df[df[col].isna()]
        if len(bad):
            _fail(table, f"{len(bad)} null values in {col}", bad.head().to_dict("records"))


def exists_in(df: pd.DataFrame, col: str, allowed: Iterable, table: str) -> None:
    """Every non-null value of `col` is in `allowed` (a foreign-key check)."""
    allowed = set(allowed)
    bad = df[df[col].notna() & ~df[col].isin(allowed)]
    if len(bad):
        _fail(table, f"{len(bad)} values of {col} not found", bad[col].unique())


def matches(df: pd.DataFrame, col: str, pattern: re.Pattern, table: str) -> None:
    """Every non-null value of `col` matches `pattern` (an ID-format check)."""
    values = df[col].dropna()
    bad = values[~values.map(lambda v: bool(pattern.match(v)))]
    if len(bad):
        _fail(table, f"{len(bad)} values of {col} have the wrong format", bad.unique())


def not_after(df: pd.DataFrame, date_col: str, limit_col: str, table: str) -> None:
    """Time rule: an event date can't be later than the date its data was retrieved."""
    bad = df[df[date_col] > df[limit_col].str[:10]]
    if len(bad):
        _fail(table, f"{len(bad)} rows dated after retrieval", bad[[date_col, limit_col]].values)
