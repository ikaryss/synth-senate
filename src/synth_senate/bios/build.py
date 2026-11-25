"""Build `bios` (docs/schema.md) from the downloaded Wikipedia versions.

One row per distinct Wikipedia revision of each senator's article (all versions in
`raw/bios/wikipedia/revisions/`). The dataset builder later picks, for a vote on day
t, the latest version dated before t (time rule).

Skipped and logged: redirect revisions (no article of its own yet) and versions that
are empty after cleaning.

Checks (the build fails on the first problem):
- every version is in its senator's downloaded edit history
- every bioguide_id is in `senators`; key (bioguide_id, source, version_date) unique
- no nulls
- time rule: no version is dated after its file was retrieved
"""

from __future__ import annotations

import logging
import re

import pandas as pd
import pyarrow as pa

from synth_senate.bios.collect import (
    HISTORY,
    PART,
    REVISIONS,
    SOURCE,
    load_senators,
    read_history,
)
from synth_senate.bios.parse import is_redirect, parse_revisions, wikitext_to_plain
from synth_senate.common import checks
from synth_senate.common.config import Settings
from synth_senate.common.http import read_manifest
from synth_senate.common.tables import write_table

log = logging.getLogger(__name__)

BIOS_SCHEMA = pa.schema(
    [
        ("bioguide_id", pa.string()),
        ("source", pa.string()),
        ("version_date", pa.string()),
        ("text", pa.string()),
        ("url", pa.string()),
    ]
)
FILE_RE = re.compile(r"^(?P<bioguide_id>[A-Z]\d{6})_[0-9a-f]+\.json$")
# Warn if cleaning keeps less than this share of the raw words (something went wrong).
MIN_KEPT_SHARE = 0.15


def read_raw(settings: Settings) -> pd.DataFrame:
    """Parse every downloaded version into one row per revision."""
    folder = settings.raw_dir(PART, SOURCE, REVISIONS)
    files = sorted(folder.glob("*.json")) if folder.exists() else []
    if not files:
        raise FileNotFoundError(f"no files in {folder}: run `synth-senate collect bios` first")
    manifest = read_manifest(folder)
    rows, redirects, empty = {}, 0, 0
    for path in files:
        match = FILE_RE.match(path.name)
        if not match:
            continue
        for rev in parse_revisions(path.read_bytes()):
            if rev["revision_id"] in rows:
                continue
            if is_redirect(rev["wikitext"]):
                redirects += 1
                continue
            text = wikitext_to_plain(rev["wikitext"])
            raw_words, kept_words = len(rev["wikitext"].split()), len(text.split())
            if not kept_words:
                empty += 1
                log.warning(
                    "%s: revision %s is empty after cleaning, skipped",
                    path.name,
                    rev["revision_id"],
                )
                continue
            if kept_words < MIN_KEPT_SHARE * raw_words:
                log.warning(
                    "%s: revision %s kept %d of %d raw words",
                    path.name,
                    rev["revision_id"],
                    kept_words,
                    raw_words,
                )
            rows[rev["revision_id"]] = {
                "bioguide_id": match["bioguide_id"],
                "source": SOURCE,
                "version_date": rev["timestamp"][:10],
                "text": text,
                "url": f"https://en.wikipedia.org/w/index.php?oldid={rev['revision_id']}",
                "revision_id": int(rev["revision_id"]),
                "retrieved_at": manifest.get(path.name, {}).get("retrieved_at"),
            }
    log.info(
        "bios: %d versions parsed (%d redirects, %d empty skipped)", len(rows), redirects, empty
    )
    return pd.DataFrame(list(rows.values()))


def check_history(bios: pd.DataFrame, settings: Settings) -> None:
    """Every stored version must appear in its senator's downloaded edit history."""
    folder = settings.raw_dir(PART, SOURCE, HISTORY)
    for bioguide_id, group in bios.groupby("bioguide_id"):
        known = {int(r["revision_id"]) for r in read_history(folder, bioguide_id)}
        unknown = set(group.revision_id) - known
        if unknown:
            raise checks.CheckFailed(
                f"bios: {bioguide_id}: versions not in the edit history: {sorted(unknown)[:5]}"
            )


def to_table(raw: pd.DataFrame, senators: pd.DataFrame) -> pd.DataFrame:
    """Run all checks, keep one row per day, and return the table in schema form."""
    checks.not_null(raw, ["retrieved_at"], "bios")
    checks.not_after(raw, "version_date", "retrieved_at", "bios")
    bios = raw.sort_values(["bioguide_id", "revision_id"])
    same_day = bios.duplicated(["bioguide_id", "source", "version_date"], keep="last")
    if same_day.any():  # two versions saved on the same day: keep the later one
        log.info("bios: %d earlier same-day versions dropped", same_day.sum())
        bios = bios[~same_day]
    checks.exists_in(bios, "bioguide_id", senators.bioguide_id, "bios")
    checks.unique(bios, ["bioguide_id", "source", "version_date"], "bios")
    checks.not_null(bios, BIOS_SCHEMA.names, "bios")
    return bios.sort_values(["bioguide_id", "version_date"], ignore_index=True)


def build(settings: Settings) -> None:
    senators = load_senators(settings)
    bios = to_table(read_raw(settings), senators)
    check_history(bios, settings)
    out = settings.processed_dir(PART) / "bios.parquet"
    write_table(bios[BIOS_SCHEMA.names], BIOS_SCHEMA, out)
    log.info("bios: %d rows, %d senators -> %s", len(bios), bios.bioguide_id.nunique(), out)
