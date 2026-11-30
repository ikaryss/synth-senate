"""Choose senators: `--bioguide-id`, `--random N --seed S` or `--all`, plus filters.

The pool is every senator with at least one labeled vote in the dataset window
[scope_start, test_end]. Filters narrow the pool:
- several `--filter` flags must all hold (AND);
- commas inside one filter mean any of the values (OR): `state=MI,OH`.

Fields (README "Make a dataset" has the full reference):

- party, caucus, state (= !=): any affiliations period overlapping the window,
  so a party switcher matches both parties;
- congress (= !=): has a labeled vote in that Congress;
- gender (= !=): M / F from `senators`;
- has_train, has_test (=): true / false;
- n_train, n_test (= != > >= < <=): number of examples in that window;
- break_rate (= != > >= < <=): share of train-window votes against the majority of
  the other members of the senator's caucus.

`break_rate` uses only the training window (before val_start, else before the cutoff),
never validation or test votes: choosing senators by their test behavior would bias the
results. Ties in the caucus are not counted. A senator without a value for a field
(no break_rate, no gender) is left out by any filter on that field.

`--random N` sorts the pool by bioguide_id, shuffles it with the seed and takes the
first N, so the result depends only on the pool and the seed.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass

import pandas as pd

from synth_senate.datasets.config import DatasetError, train_end
from synth_senate.datasets.inputs import Base

FIELDS = {
    "party": "set",
    "caucus": "set",
    "state": "set",
    "congress": "set",
    "gender": "value",
    "has_train": "bool",
    "has_test": "bool",
    "n_train": "number",
    "n_test": "number",
    "break_rate": "number",
}
OPS = {
    "set": ("=", "!="),
    "value": ("=", "!="),
    "bool": ("=",),
    "number": ("=", "!=", ">", ">=", "<", "<="),
}
FILTER_RE = re.compile(r"^\s*([A-Za-z_]+)\s*(!=|>=|<=|=|>|<)\s*(.*?)\s*$")
VALUE_RES = {
    "party": re.compile(r"^[A-Z]{1,3}$"),
    "caucus": re.compile(r"^[DR]$"),
    "state": re.compile(r"^[A-Z]{2}$"),
    "congress": re.compile(r"^\d{2,3}$"),
    "gender": re.compile(r"^[MF]$"),
}


@dataclass(frozen=True)
class Filter:
    field: str
    op: str
    values: tuple

    def __str__(self) -> str:
        return f"{self.field}{self.op}{','.join(str(v) for v in self.values)}"


def parse_filter(text: str) -> Filter:
    m = FILTER_RE.match(text)
    if not m:
        raise DatasetError(f"filter {text!r}: write FIELD=VALUE, e.g. caucus=D")
    field, op, raw = m.group(1).lower(), m.group(2), m.group(3)
    if field not in FIELDS:
        raise DatasetError(f"filter {text!r}: unknown field {field!r}; use one of {list(FIELDS)}")
    kind = FIELDS[field]
    if op not in OPS[kind]:
        raise DatasetError(f"filter {text!r}: {field} takes {' '.join(OPS[kind])}, not {op}")
    raw_values = [v.strip() for v in raw.split(",") if v.strip()]
    if not raw_values:
        raise DatasetError(f"filter {text!r}: no value")
    if kind in ("set", "value"):
        values = tuple(v.upper() for v in raw_values)
        bad = [v for v in values if not VALUE_RES[field].match(v)]
        if bad:
            raise DatasetError(f"filter {text!r}: bad {field} value(s) {bad}")
        if field == "congress":
            values = tuple(int(v) for v in values)
        return Filter(field, op, values)
    if len(raw_values) != 1:
        raise DatasetError(f"filter {text!r}: {field} takes one value")
    if kind == "bool":
        word = raw_values[0].lower()
        if word not in ("true", "false"):
            raise DatasetError(f"filter {text!r}: {field} is true or false")
        return Filter(field, op, (word == "true",))
    try:
        number = float(raw_values[0])
    except ValueError as e:
        raise DatasetError(f"filter {text!r}: {field} needs a number") from e
    return Filter(field, op, (number,))


def senator_attributes(base: Base, cfg: dict) -> pd.DataFrame:
    """One row per senator in the pool, with every filter field (and name, last vote)."""
    lab = base.labeled
    window = lab[lab["vote_date"] >= cfg["scope_start"]]
    train = window[window["vote_date"] < train_end(cfg)]
    test = window[window["vote_date"] >= cfg["cutoff"]]
    ids = sorted(window["bioguide_id"].unique())

    aff = base.affiliations
    aff = aff[(aff["valid_from"] <= cfg["test_end"]) & (aff["valid_to"] > cfg["scope_start"])]
    attrs = pd.DataFrame(index=pd.Index(ids, name="bioguide_id"))
    for col in ("party", "caucus", "state"):
        attrs[col] = aff.groupby("bioguide_id")[col].agg(frozenset).reindex(ids)
    attrs["congress"] = window.groupby("bioguide_id")["congress"].agg(
        lambda s: frozenset(int(c) for c in s)
    )
    attrs["gender"] = base.senators["gender"].reindex(ids)
    attrs["n_train"] = train.groupby("bioguide_id").size().reindex(ids, fill_value=0)
    attrs["n_test"] = test.groupby("bioguide_id").size().reindex(ids, fill_value=0)
    attrs["has_train"] = attrs["n_train"] > 0
    attrs["has_test"] = attrs["n_test"] > 0
    counted = train[train["breaks_with_caucus"].notna()]
    rate = counted["breaks_with_caucus"].astype(bool).groupby(counted["bioguide_id"]).mean()
    attrs["break_rate"] = rate.reindex(ids)
    attrs["name"] = base.senators["full_name"].reindex(ids)
    attrs["last_vote"] = window.groupby("bioguide_id")["vote_date"].max()
    return attrs


def _compare(value, op: str, target) -> bool:
    return {
        "=": value == target,
        "!=": value != target,
        ">": value > target,
        ">=": value >= target,
        "<": value < target,
        "<=": value <= target,
    }[op]


def matches(row: pd.Series, f: Filter) -> bool:
    value = row[f.field]
    if value is None or (not isinstance(value, frozenset) and pd.isna(value)):
        return False  # unknown value: no filter on this field matches
    kind = FIELDS[f.field]
    if kind == "set":
        hit = bool(value & set(f.values))
        return hit if f.op == "=" else not hit
    if kind == "value":
        hit = value in f.values
        return hit if f.op == "=" else not hit
    if kind == "bool":
        return bool(value) == f.values[0]
    return _compare(float(value), f.op, f.values[0])


def apply_filters(attrs: pd.DataFrame, filters: list[Filter]) -> pd.DataFrame:
    keep = [all(matches(row, f) for f in filters) for _, row in attrs.iterrows()]
    return attrs[keep]


def pick_random(pool: list[str], n: int, seed: int) -> list[str]:
    """Shuffle the sorted pool with the seed and take the first n (returned sorted)."""
    order = sorted(pool)
    random.Random(seed).shuffle(order)
    return sorted(order[:n])


def check_known(ids: list[str], senators: pd.DataFrame) -> None:
    unknown = [i for i in ids if i not in senators.index]
    if unknown:
        raise DatasetError(f"unknown bioguide IDs (not in senators.parquet): {unknown}")


def choose(cfg: dict, attrs: pd.DataFrame, senators: pd.DataFrame) -> list[str]:
    """The chosen senators' bioguide IDs, sorted."""
    sel = cfg["selection"]
    if sel["mode"] == "ids":
        ids = sorted(set(sel["bioguide_ids"]))
        check_known(ids, senators)
        return ids
    filters = [parse_filter(text) for text in sel["filters"]]
    pool = apply_filters(attrs, filters)
    described = " and ".join(str(f) for f in filters) or "no filters"
    if pool.empty:
        raise DatasetError(f"no senator matches {described}")
    if sel["mode"] == "all":
        return sorted(pool.index)
    if sel["n"] > len(pool):
        raise DatasetError(f"--random {sel['n']}: only {len(pool)} senators match {described}")
    return pick_random(list(pool.index), sel["n"], cfg["seed"])
