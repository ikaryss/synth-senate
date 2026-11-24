"""Build `bios` (docs/schema.md) from the downloaded Wikipedia API responses.

One row per distinct Wikipedia revision of each senator's article. A revision that
answers several requested dates (the article wasn't edited in between) is stored
once; the dataset builder later picks, for a vote on day t, the latest version dated
before t (time rule).

Files without a usable revision (article not created yet, title was a redirect,
API error) are skipped and logged: there is no biography for that date.

Checks (the build fails on the first problem):
- every bioguide_id is in `senators`; key (bioguide_id, source, version_date) unique
- no nulls; no empty texts
- time rule: no version is dated after its file was retrieved
- leakage: a version requested "as of" a date is never dated after that date
"""

from __future__ import annotations

import logging
import re

import pandas as pd
import pyarrow as pa

from synth_senate.bios.collect import PART, SOURCE, load_senators
from synth_senate.bios.parse import NoRevision, parse_response, wikitext_to_plain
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
FILE_RE = re.compile(
    r"^(?P<bioguide_id>[A-Z]\d{6})_(?:asof_(?P<as_of>\d{4}-\d{2}-\d{2})|current)\.json$"
)
# Warn if cleaning keeps less than this share of the raw words (something went wrong).
MIN_KEPT_SHARE = 0.15


def read_raw(settings: Settings) -> pd.DataFrame:
    """Parse every downloaded response into one row per file (before de-duplication)."""
    folder = settings.raw_dir(PART, SOURCE)
    files = sorted(folder.glob("*.json")) if folder.exists() else []
    if not files:
        raise FileNotFoundError(f"no files in {folder}: run `synth-senate collect bios` first")
    manifest = read_manifest(folder)
    rows, skipped = [], []
    for path in files:
        match = FILE_RE.match(path.name)
        if not match:
            continue
        try:
            rev = parse_response(path.read_bytes())
        except NoRevision as e:
            skipped.append(f"{path.name}: {e}")
            continue
        text = wikitext_to_plain(rev["wikitext"])
        raw_words, kept_words = len(rev["wikitext"].split()), len(text.split())
        if raw_words and kept_words < MIN_KEPT_SHARE * raw_words:
            log.warning("%s: cleaned text has %d of %d raw words", path.name, kept_words, raw_words)
        rows.append(
            {
                "bioguide_id": match["bioguide_id"],
                "source": SOURCE,
                "version_date": rev["timestamp"][:10],
                "text": text,
                "url": f"https://en.wikipedia.org/w/index.php?oldid={rev['revision_id']}",
                "revision_id": int(rev["revision_id"]),
                "as_of": match["as_of"],
                "retrieved_at": manifest.get(path.name, {}).get("retrieved_at"),
            }
        )
    for line in skipped:
        log.info("skipped %s", line)
    log.info("bios: %d files parsed, %d without a biography", len(rows), len(skipped))
    return pd.DataFrame(rows)


def to_table(raw: pd.DataFrame, senators: pd.DataFrame) -> pd.DataFrame:
    """Run all checks, keep one row per revision, and return the table in schema form."""
    checks.not_null(raw, ["retrieved_at"], "bios")
    dated = raw.dropna(subset=["as_of"])
    leaked = dated[dated.version_date > dated.as_of]
    if len(leaked):
        raise checks.CheckFailed(
            f"bios: {len(leaked)} versions dated after the requested date: "
            f"{leaked[['bioguide_id', 'as_of', 'version_date']].head().to_dict('records')}"
        )
    checks.not_after(raw, "version_date", "retrieved_at", "bios")

    bios = raw.sort_values("retrieved_at").drop_duplicates(
        ["bioguide_id", "revision_id"], keep="last"
    )
    same_day = bios.duplicated(["bioguide_id", "source", "version_date"], keep="last")
    if same_day.any():  # two different revisions saved on the same day: keep the later one
        log.warning("bios: %d same-day revisions dropped (kept the later one)", same_day.sum())
        bios = bios.sort_values("revision_id").drop_duplicates(
            ["bioguide_id", "source", "version_date"], keep="last"
        )

    checks.exists_in(bios, "bioguide_id", senators.bioguide_id, "bios")
    checks.unique(bios, ["bioguide_id", "source", "version_date"], "bios")
    checks.not_null(bios, BIOS_SCHEMA.names, "bios")
    empty = bios[bios.text.str.strip() == ""]
    if len(empty):
        raise checks.CheckFailed(f"bios: {len(empty)} empty texts: {empty.url.head().tolist()}")
    return bios.sort_values(["bioguide_id", "version_date"], ignore_index=True)[BIOS_SCHEMA.names]


def build(settings: Settings) -> None:
    senators = load_senators(settings)
    bios = to_table(read_raw(settings), senators)
    out = settings.processed_dir(PART) / "bios.parquet"
    write_table(bios, BIOS_SCHEMA, out)
    log.info("bios: %d rows, %d senators -> %s", len(bios), bios.bioguide_id.nunique(), out)
