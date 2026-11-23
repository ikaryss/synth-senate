"""Build `senators` and `affiliations` (docs/schema.md) from congress-legislators.

Scope: everyone with a Senate term ending after `scope_start` (decisions.md D2).
`affiliations` has one row per Senate period with one party, in half-open
[valid_from, valid_to) form (D5):

- A term's recorded `end` is the scheduled end (a Jan 3 date) or, for early
  departures, the last day served. Early ends get one day added.
- Mid-term party changes (`party_affiliations`) split a term. The source writes the
  switch day inconsistently (Manchin: D ends 2024-05-31, I starts 2024-05-31;
  Sinema: D ends 2022-12-08, I starts 2022-12-09), so each piece ends where the next
  one starts.
- Back-to-back terms can overlap by a day (Ricketts' appointment ends 2024-11-05,
  his elected term starts 2024-11-05), so a period is cut at the next one's start.
- The source can lag: a member listed in legislators-current.json whose last term is
  a Senate term that "ended" before the download date is still serving, but their
  new term isn't recorded yet (Husted, Moody after the 2026-11-03 special elections).
  That last period is extended through the download date, with a warning (D14).
"""

from __future__ import annotations

import json
import logging
from datetime import date, timedelta

import pandas as pd
import pyarrow as pa

from synth_senate.common import checks
from synth_senate.common.config import Settings
from synth_senate.common.http import read_manifest
from synth_senate.common.tables import write_table
from synth_senate.senators.collect import FILES, PART, SOURCE

log = logging.getLogger(__name__)

SENATORS_SCHEMA = pa.schema(
    [
        ("bioguide_id", pa.string()),
        ("lis_id", pa.string()),
        ("wikipedia_title", pa.string()),
        ("first_name", pa.string()),
        ("last_name", pa.string()),
        ("full_name", pa.string()),
        ("birthday", pa.string()),
        ("gender", pa.string()),
    ]
)
AFFILIATIONS_SCHEMA = pa.schema(
    [
        ("bioguide_id", pa.string()),
        ("valid_from", pa.string()),
        ("valid_to", pa.string()),
        ("state", pa.string()),
        ("party", pa.string()),
        ("caucus", pa.string()),
    ]
)
PARTY_CODES = {"Democrat": "D", "Republican": "R", "Independent": "I"}


def _next_day(iso: str) -> str:
    return (date.fromisoformat(iso) + timedelta(days=1)).isoformat()


def _party_and_caucus(record: dict, bioguide_id: str) -> tuple[str, str]:
    party = PARTY_CODES.get(record["party"])
    if party is None:
        raise checks.CheckFailed(f"{bioguide_id}: unknown party {record['party']!r}")
    if party in ("D", "R"):
        return party, party
    caucus = PARTY_CODES.get(record.get("caucus") or "")
    if caucus not in ("D", "R"):
        raise checks.CheckFailed(f"{bioguide_id}: independent without D/R caucus: {record}")
    return party, caucus


def senate_periods(person: dict) -> list[dict]:
    """All Senate periods of one person, sorted, half-open, without overlaps."""
    bioguide_id = person["id"]["bioguide"]
    periods = []
    for term in person["terms"]:
        if term["type"] != "sen":
            continue
        term_end = term["end"] if term["end"].endswith("-01-03") else _next_day(term["end"])
        pieces = term.get("party_affiliations") or [term]
        pieces = sorted(pieces, key=lambda p: p["start"])
        for i, piece in enumerate(pieces):
            valid_to = pieces[i + 1]["start"] if i + 1 < len(pieces) else term_end
            party, caucus = _party_and_caucus({**term, **piece}, bioguide_id)
            periods.append(
                {
                    "bioguide_id": bioguide_id,
                    "valid_from": piece["start"],
                    "valid_to": valid_to,
                    "state": term["state"],
                    "party": party,
                    "caucus": caucus,
                }
            )
    periods.sort(key=lambda p: p["valid_from"])
    for current, following in zip(periods, periods[1:], strict=False):
        current["valid_to"] = min(current["valid_to"], following["valid_from"])
    return periods


def in_scope(person: dict, scope_start: str) -> bool:
    return any(t["type"] == "sen" and t["end"] > scope_start for t in person["terms"])


def senator_row(person: dict) -> dict:
    name, ids, bio = person["name"], person["id"], person.get("bio", {})
    return {
        "bioguide_id": ids["bioguide"],
        "lis_id": ids.get("lis"),
        "wikipedia_title": ids.get("wikipedia"),
        "first_name": name["first"],
        "last_name": name["last"],
        "full_name": name.get("official_full") or f"{name['first']} {name['last']}",
        "birthday": bio.get("birthday"),
        "gender": bio.get("gender"),
    }


def extend_lagging_term(periods: list[dict], as_of: str) -> None:
    """For a current member: extend a last period that ends before `as_of` (D14)."""
    last = periods[-1]
    if last["valid_to"] <= as_of:
        log.warning(
            "%s: listed as current, but last Senate term ends %s (source not updated yet); "
            "extending it through %s",
            last["bioguide_id"],
            last["valid_to"],
            as_of,
        )
        last["valid_to"] = _next_day(as_of)


def build_tables(
    people: list[dict], scope_start: str, current_ids: set[str] = frozenset(), as_of: str = ""
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """`current_ids`: people in legislators-current.json, downloaded on `as_of`."""
    people = [p for p in people if in_scope(p, scope_start)]
    senators = pd.DataFrame([senator_row(p) for p in people], columns=SENATORS_SCHEMA.names)
    rows = []
    for person in people:
        periods = senate_periods(person)
        if person["id"]["bioguide"] in current_ids and person["terms"][-1]["type"] == "sen":
            extend_lagging_term(periods, as_of)
        rows += periods
    affiliations = pd.DataFrame(rows, columns=AFFILIATIONS_SCHEMA.names)
    senators = senators.sort_values("bioguide_id", ignore_index=True)
    affiliations = affiliations.sort_values(["bioguide_id", "valid_from"], ignore_index=True)

    checks.unique(senators, ["bioguide_id"], "senators")
    checks.unique(senators, ["lis_id"], "senators")
    checks.not_null(senators, ["bioguide_id", "lis_id", "first_name", "last_name"], "senators")
    checks.unique(affiliations, ["bioguide_id", "valid_from"], "affiliations")
    checks.not_null(affiliations, AFFILIATIONS_SCHEMA.names, "affiliations")
    empty = affiliations[affiliations.valid_from >= affiliations.valid_to]
    if len(empty):
        raise checks.CheckFailed(f"affiliations: periods with no days: {empty.values[:5]}")
    return senators, affiliations


def build(settings: Settings) -> None:
    folder = settings.raw_dir(PART, SOURCE)
    loaded = {}
    for name in FILES:
        path = folder / name
        if not path.exists():
            raise FileNotFoundError(f"{path} missing: run `synth-senate collect senators` first")
        loaded[name] = json.loads(path.read_text())
    manifest = read_manifest(folder)
    current = {p["id"]["bioguide"] for p in loaded["legislators-current.json"]}
    as_of = manifest["legislators-current.json"]["retrieved_at"][:10]
    people = loaded["legislators-current.json"] + loaded["legislators-historical.json"]
    senators, affiliations = build_tables(people, settings.scope_start, current, as_of)

    retrieved = min(r["retrieved_at"] for r in manifest.values())
    starts = affiliations.assign(retrieved_at=retrieved)
    checks.not_after(starts, "valid_from", "retrieved_at", "affiliations")

    out = settings.processed_dir(PART)
    write_table(senators, SENATORS_SCHEMA, out / "senators.parquet")
    write_table(affiliations, AFFILIATIONS_SCHEMA, out / "affiliations.parquet")
    log.info(
        "senators: %d rows, affiliations: %d rows -> %s", len(senators), len(affiliations), out
    )
