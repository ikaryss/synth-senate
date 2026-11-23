"""Build `rollcalls` and `votes` (docs/schema.md) from the downloaded vote XML.

Needs the processed `senators` and `affiliations` tables (run `build senators` first)
to translate senate.gov `lis_member_id` to `bioguide_id` and to check that every
senator-vote falls in exactly one Senate period.

Checks (the build fails on the first problem):
- every vote listed in a session's menu has been downloaded
- per vote, Yea+Guilty and Nay+Not Guilty positions equal the official counts
- every lis_member_id maps to a senator; keys unique; ID formats valid
- every senator-vote falls in exactly one affiliations period
- time rule: no vote is dated after its file was retrieved
"""

from __future__ import annotations

import logging

import pandas as pd
import pyarrow as pa

from synth_senate.common import checks
from synth_senate.common.config import Settings
from synth_senate.common.http import read_manifest
from synth_senate.common.ids import MEASURE_ID_RE, VOTE_ID_RE
from synth_senate.common.tables import read_table, write_table
from synth_senate.votes.collect import MENU_FILE, PART, SOURCE, vote_file
from synth_senate.votes.parse import parse_menu, parse_vote

log = logging.getLogger(__name__)

ROLLCALLS_SCHEMA = pa.schema(
    [
        ("vote_id", pa.string()),
        ("congress", pa.int16()),
        ("session", pa.int8()),
        ("roll_number", pa.int16()),
        ("vote_datetime_et", pa.string()),
        ("vote_date", pa.string()),
        ("question", pa.string()),
        ("question_text", pa.string()),
        ("vote_title", pa.string()),
        ("document_text", pa.string()),
        ("amendment_purpose", pa.string()),
        ("majority_requirement", pa.string()),
        ("measure_id", pa.string()),
        ("amendment_id", pa.string()),
    ]
)
VOTES_SCHEMA = pa.schema(
    [("vote_id", pa.string()), ("bioguide_id", pa.string()), ("position", pa.string())]
)
# As published. "Present, Giving Live Pair": a present senator pairs with an absent one
# (cancelling both votes); counted as neither yea nor nay.
POSITIONS = {
    "Yea",
    "Nay",
    "Not Voting",
    "Present",
    "Present, Giving Live Pair",
    "Guilty",
    "Not Guilty",
}
YEA, NAY = {"Yea", "Guilty"}, {"Nay", "Not Guilty"}


def _check_counts(parsed: dict) -> None:
    positions = [m["position"] for m in parsed["members"]]
    yeas = sum(p in YEA for p in positions)
    nays = sum(p in NAY for p in positions)
    counts = parsed["counts"]
    if (yeas, nays) != (counts["yeas"], counts["nays"]):
        raise checks.CheckFailed(
            f"{parsed['rollcall']['vote_id']}: positions give {yeas}-{nays}, "
            f"official count is {counts['yeas']}-{counts['nays']}"
        )


def read_raw(settings: Settings) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Parse every downloaded session into (rollcalls, raw member votes with lis_id)."""
    root = settings.raw_dir(PART, SOURCE)
    folders = sorted(p for p in root.glob("*-*") if (p / MENU_FILE).exists())
    if not folders:
        raise FileNotFoundError(f"no sessions in {root}: run `synth-senate collect votes` first")
    rollcalls, members = [], []
    for folder in folders:
        congress, session = (int(x) for x in folder.name.split("-"))
        manifest = read_manifest(folder)
        rolls = parse_menu((folder / MENU_FILE).read_bytes())
        missing = [r for r in rolls if not (folder / vote_file(congress, session, r)).exists()]
        if missing:
            raise checks.CheckFailed(
                f"{folder.name}: {len(missing)} listed votes not downloaded, e.g. {missing[:5]}; "
                "run `synth-senate collect votes` again"
            )
        for roll in rolls:
            name = vote_file(congress, session, roll)
            parsed = parse_vote((folder / name).read_bytes())
            _check_counts(parsed)
            rollcall = parsed["rollcall"]
            rollcall["retrieved_at"] = manifest.get(name, {}).get("retrieved_at")
            rollcalls.append(rollcall)
            members += [{"vote_id": rollcall["vote_id"], **m} for m in parsed["members"]]
        log.info("%s: %d votes parsed", folder.name, len(rolls))
    return pd.DataFrame(rollcalls), pd.DataFrame(members)


def to_tables(
    rollcalls: pd.DataFrame,
    members: pd.DataFrame,
    senators: pd.DataFrame,
    affiliations: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Translate IDs, run all checks, and return (rollcalls, votes) in schema form."""
    checks.not_null(
        rollcalls,
        ["question", "question_text", "majority_requirement", "retrieved_at"],
        "rollcalls",
    )
    checks.unique(rollcalls, ["vote_id"], "rollcalls")
    checks.matches(rollcalls, "vote_id", VOTE_ID_RE, "rollcalls")
    checks.matches(rollcalls, "measure_id", MEASURE_ID_RE, "rollcalls")
    checks.matches(rollcalls, "amendment_id", MEASURE_ID_RE, "rollcalls")
    checks.not_after(rollcalls, "vote_date", "retrieved_at", "rollcalls")

    checks.exists_in(members, "position", POSITIONS, "votes")
    checks.exists_in(members, "lis_id", senators.lis_id, "votes")
    votes = members.merge(senators[["lis_id", "bioguide_id"]], on="lis_id", how="left")
    checks.unique(votes, ["vote_id", "bioguide_id"], "votes")

    # Exactly one Senate period per senator-vote.
    dated = votes[["vote_id", "bioguide_id"]].merge(
        rollcalls[["vote_id", "vote_date"]], on="vote_id"
    )
    joined = dated.merge(affiliations, on="bioguide_id")
    inside = joined[(joined.valid_from <= joined.vote_date) & (joined.vote_date < joined.valid_to)]
    n_periods = inside.groupby(["vote_id", "bioguide_id"]).size()
    n_periods = dated.set_index(["vote_id", "bioguide_id"]).index.map(n_periods).fillna(0)
    bad = dated[n_periods != 1]
    if len(bad):
        raise checks.CheckFailed(
            f"votes: {len(bad)} senator-votes not in exactly one affiliations period: "
            f"{bad.head().to_dict('records')}"
        )

    rollcalls = rollcalls.sort_values("vote_id", ignore_index=True)
    votes = votes.sort_values(["vote_id", "bioguide_id"], ignore_index=True)
    return rollcalls[ROLLCALLS_SCHEMA.names], votes[VOTES_SCHEMA.names]


def build(settings: Settings) -> None:
    senators_dir = settings.processed_dir("senators")
    if not (senators_dir / "senators.parquet").exists():
        raise FileNotFoundError("senators table missing: run `synth-senate build senators` first")
    senators = read_table(senators_dir / "senators.parquet")
    affiliations = read_table(senators_dir / "affiliations.parquet")

    rollcalls, members = read_raw(settings)
    rollcalls, votes = to_tables(rollcalls, members, senators, affiliations)

    out = settings.processed_dir(PART)
    write_table(rollcalls, ROLLCALLS_SCHEMA, out / "rollcalls.parquet")
    write_table(votes, VOTES_SCHEMA, out / "votes.parquet")
    log.info("rollcalls: %d rows, votes: %d rows -> %s", len(rollcalls), len(votes), out)
