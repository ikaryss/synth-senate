"""Read the processed tables for `make-dataset` and add per-vote facts.

Only `data/processed/` tables are read: never raw files, never the network. No row
dated after the dataset's `test_end` is loaded, so nothing after the window can reach
an example (time rule 3).

Per-vote facts for evaluation (`meta`, never shown to the model, time rule 4):
- `caucus_yea` / `caucus_nay`: the *other* members of the senator's caucus (the
  senator's own vote is not counted), and `caucus_majority` from them: Yea, Nay or tie;
- `other_caucus_majority` and `party_line` (the two caucus majorities are opposite);
- `yea_total`, `nay_total`, `margin = |yea_total - nay_total|` for the whole Senate.
Counts use the label rule (Yea + Guilty, Nay + Not Guilty); other positions don't count.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.compute as pc
import pyarrow.parquet as pq

from synth_senate.common.checks import CheckFailed
from synth_senate.common.config import Settings
from synth_senate.common.tables import read_table
from synth_senate.datasets.config import LABEL_RULES, DatasetError

log = logging.getLogger(__name__)

# table -> (part, file)
TABLES = {
    "senators": ("senators", "senators.parquet"),
    "affiliations": ("senators", "affiliations.parquet"),
    "rollcalls": ("votes", "rollcalls.parquet"),
    "votes": ("votes", "votes.parquet"),
    "bios": ("bios", "bios.parquet"),
    "speeches": ("speeches", "speeches.parquet"),
}
OTHER_CAUCUS = {"D": "R", "R": "D"}


def table_path(settings: Settings, table: str) -> Path:
    part, name = TABLES[table]
    path = settings.processed_dir(part) / name
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Get the tables with: hf download {settings.hf_repo} "
            f'--type dataset --local-dir data --include "processed/*"'
        )
    return path


@dataclass
class Base:
    """Tables every dataset needs. `labeled` has one row per senator-vote with a label."""

    senators: pd.DataFrame  # indexed by bioguide_id
    affiliations: pd.DataFrame
    labeled: pd.DataFrame
    tables: list[str]  # names of the tables read (for meta.json)


@dataclass
class ContextTables:
    bios: pd.DataFrame | None
    speeches: pd.DataFrame | None
    tables: list[str]


def _majority(yea: np.ndarray, nay: np.ndarray) -> np.ndarray:
    return np.where(yea > nay, "Yea", np.where(nay > yea, "Nay", "tie"))


def _with_affiliation(votes: pd.DataFrame, affiliations: pd.DataFrame) -> pd.DataFrame:
    """Add party, caucus and state on the vote date: the one period with
    valid_from <= vote_date < valid_to (valid_to is used here only, never shown)."""
    m = votes.merge(affiliations, on="bioguide_id", how="left")
    m = m[(m["valid_from"] <= m["vote_date"]) & (m["vote_date"] < m["valid_to"])]
    per_vote = m.groupby(["vote_id", "bioguide_id"]).size()
    if len(per_vote) != len(votes) or (per_vote != 1).any():
        found = set(per_vote[per_vote == 1].index)
        bad = [
            k for k in zip(votes["vote_id"], votes["bioguide_id"], strict=True) if k not in found
        ]
        raise CheckFailed(
            f"votes: {len(bad)} senator-votes not in exactly one affiliations period; "
            f"examples: {bad[:5]}"
        )
    unknown = sorted(set(m["caucus"]) - set(OTHER_CAUCUS))
    if unknown:
        raise CheckFailed(f"affiliations: caucus must be D or R, found {unknown}")
    return m.drop(columns=["valid_from", "valid_to"]).reset_index(drop=True)


def _with_vote_facts(v: pd.DataFrame) -> pd.DataFrame:
    yea = (v["label"] == "Yea").to_numpy(dtype=int)
    nay = (v["label"] == "Nay").to_numpy(dtype=int)
    counts = pd.DataFrame({"vote_id": v["vote_id"], "caucus": v["caucus"], "yea": yea, "nay": nay})
    by_caucus = counts.groupby(["vote_id", "caucus"])[["yea", "nay"]].sum()
    own = by_caucus.reindex(pd.MultiIndex.from_arrays([v["vote_id"], v["caucus"]])).to_numpy()
    other_keys = pd.MultiIndex.from_arrays([v["vote_id"], v["caucus"].map(OTHER_CAUCUS)])
    other = by_caucus.reindex(other_keys).fillna(0).to_numpy(dtype=int)

    v = v.copy()
    v["caucus_yea"] = own[:, 0] - yea
    v["caucus_nay"] = own[:, 1] - nay
    majority = _majority(v["caucus_yea"].to_numpy(), v["caucus_nay"].to_numpy())
    v["caucus_majority"] = majority
    v["breaks_with_caucus"] = [
        None if m == "tie" else bool(label != m)
        for label, m in zip(v["label"], majority, strict=True)
    ]
    own_full = _majority(own[:, 0], own[:, 1])
    other_full = _majority(other[:, 0], other[:, 1])
    v["other_caucus_majority"] = other_full
    v["party_line"] = (own_full != "tie") & (other_full != "tie") & (own_full != other_full)
    totals = counts.groupby("vote_id")[["yea", "nay"]].transform("sum")
    v["yea_total"] = totals["yea"].to_numpy()
    v["nay_total"] = totals["nay"].to_numpy()
    v["margin"] = (v["yea_total"] - v["nay_total"]).abs()
    v["measure_type"] = v["measure_id"].str.split("-").str[1]
    return v


def load_base(settings: Settings, cfg: dict) -> Base:
    """Read senators, affiliations, rollcalls and votes; resolve `cfg["test_end"]`."""
    senators = read_table(table_path(settings, "senators")).set_index("bioguide_id", drop=False)
    affiliations = read_table(table_path(settings, "affiliations"))
    rollcalls = read_table(table_path(settings, "rollcalls"))
    votes = read_table(table_path(settings, "votes"))

    last_vote = rollcalls["vote_date"].max()
    if cfg["test_end"] is None:
        cfg["test_end"] = last_vote
    elif cfg["test_end"] > last_vote:
        raise DatasetError(f"test_end {cfg['test_end']} is after the last vote ({last_vote})")
    if cfg["test_end"] < cfg["cutoff"]:
        raise DatasetError(f"test_end {cfg['test_end']} is before the cutoff {cfg['cutoff']}")
    rollcalls = rollcalls[rollcalls["vote_date"] <= cfg["test_end"]]

    rule = LABEL_RULES[cfg["label_rule"]]
    labeled = votes[votes["position"].isin(list(rule))].copy()
    labeled["label"] = labeled["position"].map(rule)
    labeled = labeled.merge(rollcalls, on="vote_id", how="inner")
    labeled = _with_affiliation(labeled, affiliations)
    labeled = _with_vote_facts(labeled)
    labeled = labeled.sort_values(["bioguide_id", "vote_datetime_et", "vote_id"]).reset_index(
        drop=True
    )
    return Base(senators, affiliations, labeled, ["senators", "affiliations", "rollcalls", "votes"])


def load_context(
    settings: Settings, cfg: dict, bioguide_ids: list[str], needed: str | None
) -> ContextTables:
    """Read bios and speeches of the chosen senators, dated on or before test_end.

    `needed` is the last vote day before the dataset's last example: the newest day
    whose speeches a prompt can use. The speeches table must reach it; otherwise late
    examples would quietly lose their speeches.
    """
    ids = list(bioguide_ids)
    bios = speeches = None
    tables = []
    if cfg["bios"]["enabled"]:
        path = table_path(settings, "bios")
        bios = pq.read_table(
            path,
            columns=["bioguide_id", "version_date", "text", "url"],
            filters=[("bioguide_id", "in", ids), ("version_date", "<=", cfg["test_end"])],
        ).to_pandas()
        tables.append("bios")
    if cfg["speeches"]["enabled"]:
        path = table_path(settings, "speeches")
        usable = cfg["speeches"]["k"] != 0 and cfg["speeches"]["lookback_days"] != 0
        newest = pc.max(pq.read_table(path, columns=["speech_date"])["speech_date"]).as_py()
        if usable and needed is not None and (newest is None or newest < needed):
            raise DatasetError(
                f"speeches end on {newest}, but the dataset's last prompts need speeches "
                f"through {needed}; set an earlier --test-end or use --no-speeches"
            )
        speeches = pq.read_table(
            path,
            columns=["speech_id", "bioguide_id", "speech_date", "title", "text"],
            filters=[("bioguide_id", "in", ids), ("speech_date", "<=", cfg["test_end"])],
        ).to_pandas()
        speeches = speeches[speeches["text"].str.len() >= cfg["speeches"]["min_chars"]]
        tables.append("speeches")
    return ContextTables(bios, speeches, tables)
