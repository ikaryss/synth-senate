import re
import shutil

import httpx
import pandas as pd
import pytest
from conftest import FIXTURES

from synth_senate.common.checks import CheckFailed
from synth_senate.common.http import Downloader
from synth_senate.common.tables import read_table, write_table
from synth_senate.senators.build import AFFILIATIONS_SCHEMA, SENATORS_SCHEMA
from synth_senate.votes import build, collect
from synth_senate.votes.parse import parse_menu, parse_vote, parse_vote_datetime

VOTES = FIXTURES / "votes"


def parsed(name):
    return parse_vote((VOTES / f"vote_{name}.xml").read_bytes())


def test_vote_datetime():
    assert parse_vote_datetime("February 13, 2024,  05:14 AM") == "2024-02-13 05:14"
    assert parse_vote_datetime("January 20, 2025,  06:35 PM") == "2025-01-20 18:35"


def test_bill_passage():
    p = parsed("118_2_00048")
    r = p["rollcall"]
    assert r["vote_id"] == "s118-2-00048"
    assert r["vote_datetime_et"] == "2024-02-13 05:14" and r["vote_date"] == "2024-02-13"
    assert r["measure_id"] == "118-hr-815" and r["amendment_id"] is None
    assert r["question"] == "On Passage of the Bill"
    assert r["amendment_purpose"] is None  # "No Statement of Purpose on File."
    assert p["counts"]["yeas"] == 70 and len(p["members"]) == 100


def test_partitioned_nomination():
    r = parsed("119_1_00008")["rollcall"]
    assert r["measure_id"] == "119-pn-11-13"
    assert r["document_text"] == "Marco Rubio, of Florida, to be Secretary of State"


def test_amendment_vote_points_at_amended_bill():
    r = parsed("113_1_00238")["rollcall"]
    assert r["measure_id"] == "113-s-1197"
    assert r["amendment_id"] == "113-samdt-2175"
    assert r["amendment_purpose"].startswith("To propose an alternative to section 1033")
    assert r["majority_requirement"] == "3/5"


def test_en_bloc_and_documentless_votes_have_null_measure():
    assert parsed("119_1_00655")["rollcall"]["measure_id"] is None  # ~100 nominations at once
    assert parsed("118_2_00132")["rollcall"]["measure_id"] is None  # impeachment point of order


def test_motion_to_adjourn_on_a_nomination():
    r = parsed("113_1_00240")["rollcall"]
    assert r["question"] == "On the Motion to Adjourn" and r["measure_id"] == "113-pn-527"


def test_tie_breaker_not_among_members():
    p = parsed("119_1_00015")
    assert len(p["members"]) == 100
    assert sum(m["position"] == "Yea" for m in p["members"]) == 50


def test_guilty_positions_and_counts():
    p = parsed("117_1_00059")
    build._check_counts(p)  # Guilty counts as yea, Not Guilty as nay
    assert {m["position"] for m in p["members"]} == {"Guilty", "Not Guilty"}


def test_count_mismatch_fails():
    p = parsed("118_2_00048")
    p["counts"]["yeas"] += 1
    with pytest.raises(CheckFailed):
        build._check_counts(p)


# ---- build from a fake data folder -------------------------------------------------


def menu_xml(rolls):
    votes = "".join(f"<vote><vote_number>{r:05d}</vote_number></vote>" for r in rolls)
    return f"<vote_summary><votes>{votes}</votes></vote_summary>".encode()


def install_raw(settings, names, retrieved_at="2026-11-23T00:00:00Z"):
    """Copy fixture vote files into data/raw/ with a menu and manifest."""
    sessions = {}
    for name in names:
        c, s, r = (int(x) for x in name.split("_"))
        sessions.setdefault((c, s), []).append(r)
    for (c, s), rolls in sessions.items():
        folder = collect.session_dir(settings, c, s)
        folder.mkdir(parents=True)
        (folder / collect.MENU_FILE).write_bytes(menu_xml(rolls))
        lines = []
        for r in rolls:
            file = collect.vote_file(c, s, r)
            shutil.copy(VOTES / file, folder / file)
            lines.append(f'{{"file": "{file}", "retrieved_at": "{retrieved_at}"}}')
        (folder / "manifest.jsonl").write_text("\n".join(lines) + "\n")


def install_fake_senators(settings, names, valid_from="2000-01-01", valid_to="2100-01-01"):
    """One fake senator per lis_id found in the fixtures, serving 2000-2100."""
    lis_ids = sorted({m["lis_id"] for n in names for m in parsed(n)["members"]})
    senators = pd.DataFrame(
        {
            "bioguide_id": [f"X{i[1:]}" for i in lis_ids],
            "lis_id": lis_ids,
            "first_name": "F",
            "last_name": "L",
            "full_name": "F L",
        }
    )
    for col in SENATORS_SCHEMA.names:
        if col not in senators:
            senators[col] = None
    aff = pd.DataFrame(
        {
            "bioguide_id": senators.bioguide_id,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "state": "XX",
            "party": "D",
            "caucus": "D",
        }
    )
    out = settings.processed_dir("senators")
    write_table(senators, SENATORS_SCHEMA, out / "senators.parquet")
    write_table(aff, AFFILIATIONS_SCHEMA, out / "affiliations.parquet")


ALL = [p.stem.removeprefix("vote_") for p in sorted(VOTES.glob("vote_*.xml"))]


def test_build_end_to_end(settings):
    install_raw(settings, ALL)
    install_fake_senators(settings, ALL)
    build.build(settings)
    out = settings.processed_dir("votes")
    rollcalls = read_table(out / "rollcalls.parquet")
    votes = read_table(out / "votes.parquet")
    assert list(rollcalls.columns) == build.ROLLCALLS_SCHEMA.names
    assert list(votes.columns) == build.VOTES_SCHEMA.names
    assert len(rollcalls) == len(ALL)
    assert len(votes) == sum(len(parsed(n)["members"]) for n in ALL)
    assert votes.bioguide_id.str.match(r"^X\d+$").all()
    assert rollcalls.vote_id.is_monotonic_increasing


def test_build_fails_on_unknown_senator(settings):
    install_raw(settings, ["118_2_00048"])
    install_fake_senators(settings, ["113_1_00238"])  # different senators
    with pytest.raises(CheckFailed, match="lis_id not found"):
        build.build(settings)


def test_build_fails_when_vote_outside_service_period(settings):
    install_raw(settings, ["118_2_00048"])
    install_fake_senators(settings, ["118_2_00048"], valid_to="2024-02-13")  # ends the day of vote
    with pytest.raises(CheckFailed, match="exactly one affiliations period"):
        build.build(settings)


def test_build_fails_on_missing_vote_file(settings):
    install_raw(settings, ["118_2_00048"])
    folder = collect.session_dir(settings, 118, 2)
    (folder / collect.MENU_FILE).write_bytes(menu_xml([47, 48]))
    install_fake_senators(settings, ["118_2_00048"])
    with pytest.raises(CheckFailed, match="not downloaded"):
        build.build(settings)


def test_build_fails_when_vote_dated_after_retrieval(settings):
    install_raw(settings, ["118_2_00048"], retrieved_at="2024-01-01T00:00:00Z")
    install_fake_senators(settings, ["118_2_00048"])
    with pytest.raises(CheckFailed, match="dated after retrieval"):
        build.build(settings)


# ---- collect with a fake senate.gov ---------------------------------------------


def test_collect_session(settings):
    requests = []

    def handler(request):
        requests.append(str(request.url))
        path = request.url.path
        if path.endswith("vote_menu_118_2.xml"):
            return httpx.Response(200, content=menu_xml([48]))
        if path.endswith("vote_menu_118_1.xml"):  # pretend session 1 doesn't exist
            return httpx.Response(302, headers={"Location": "/file_not_found.htm"})
        name = path.rsplit("/", 1)[-1]
        return httpx.Response(200, content=(VOTES / name).read_bytes())

    with Downloader("t", 0, transport=httpx.MockTransport(handler), sleep=lambda s: None) as d:
        collect.collect(settings, congress=118, downloader=d)
        collect.collect(settings, congress=118, downloader=d)  # second run: menu only
    folder = collect.session_dir(settings, 118, 2)
    assert (folder / "vote_118_2_00048.xml").exists()
    assert not collect.session_dir(settings, 118, 1).exists()
    vote_requests = [u for u in requests if re.search(r"vote_118_2_00048", u)]
    assert len(vote_requests) == 1
    assert parse_menu((folder / collect.MENU_FILE).read_bytes()) == [48]
