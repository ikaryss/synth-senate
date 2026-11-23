import json

import httpx
import pytest
from conftest import FIXTURES

from synth_senate.common.http import Downloader
from synth_senate.common.tables import read_table
from synth_senate.senators import build, collect


def load_people():
    return [
        p for name in collect.FILES for p in json.loads((FIXTURES / "senators" / name).read_text())
    ]


@pytest.fixture
def tables():
    return build.build_tables(load_people(), "2013-01-03")


def periods(affiliations, bioguide_id):
    rows = affiliations[affiliations.bioguide_id == bioguide_id]
    return [tuple(r) for r in rows[["valid_from", "valid_to", "party", "caucus"]].values]


def party_on(affiliations, bioguide_id, day):
    a = affiliations[
        (affiliations.bioguide_id == bioguide_id)
        & (affiliations.valid_from <= day)
        & (day < affiliations.valid_to)
    ]
    return [tuple(r) for r in a[["party", "caucus"]].values]


def test_scope(tables):
    senators, _ = tables
    ids = set(senators.bioguide_id)
    assert "D000388" not in ids  # Dodd left in 2011
    assert "P000197" not in ids  # Pelosi: House only
    assert "K000148" in ids  # Kerry served until 2013-02-01
    assert senators.set_index("bioguide_id").loc["M001183", "lis_id"] == "S338"


def test_manchin_switch_day(tables):
    _, aff = tables
    assert party_on(aff, "M001183", "2024-05-30") == [("D", "D")]
    assert party_on(aff, "M001183", "2024-05-31") == [("I", "D")]
    assert party_on(aff, "M001183", "2025-01-03") == []  # left the Senate


def test_sinema_switch_has_no_gap(tables):
    _, aff = tables
    # The source ends the D period on 2022-12-08 and starts I on 2022-12-09.
    assert party_on(aff, "S001191", "2022-12-08") == [("D", "D")]
    assert party_on(aff, "S001191", "2022-12-09") == [("I", "D")]


def test_early_departures_include_last_day(tables):
    _, aff = tables
    assert party_on(aff, "V000137", "2025-01-09") == [("R", "R")]  # Vance voted that day
    assert party_on(aff, "V000137", "2025-01-10") == []
    assert party_on(aff, "R000595", "2025-01-20") == [("R", "R")]  # Rubio


def test_back_to_back_terms_do_not_overlap(tables):
    _, aff = tables
    assert len(party_on(aff, "R000618", "2024-11-05")) == 1  # Ricketts
    assert len(party_on(aff, "P000145", "2022-12-21")) == 1  # Padilla
    assert len(party_on(aff, "P000145", "2022-12-22")) == 1


def test_independent_caucus(tables):
    _, aff = tables
    assert set(periods(aff, "S000033")) and all(
        p[2:] == ("I", "D") for p in periods(aff, "S000033")
    )


def test_collect_and_build_end_to_end(settings):
    def handler(request):
        name = request.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, content=(FIXTURES / "senators" / name).read_bytes())

    with Downloader("t", 0, transport=httpx.MockTransport(handler), sleep=lambda s: None) as d:
        collect.collect(settings, downloader=d)
    build.build(settings)
    out = settings.processed_dir("senators")
    senators = read_table(out / "senators.parquet")
    affiliations = read_table(out / "affiliations.parquet")
    assert list(senators.columns) == build.SENATORS_SCHEMA.names
    assert list(affiliations.columns) == build.AFFILIATIONS_SCHEMA.names
    assert len(senators) == 10


def test_build_without_collect_fails(settings):
    with pytest.raises(FileNotFoundError):
        build.build(settings)


def test_current_member_with_lagging_source_is_extended():
    people = load_people()
    # Husted's appointment "ended" 2026-11-03; the source hadn't added his new term yet.
    _, aff = build.build_tables(people, "2013-01-03", {"H001104"}, as_of="2026-11-23")
    assert party_on(aff, "H001104", "2026-11-23") == [("R", "R")]
    assert party_on(aff, "H001104", "2026-11-24") == []
    # Without the "current" flag nothing is extended.
    _, aff = build.build_tables(people, "2013-01-03")
    assert party_on(aff, "H001104", "2026-11-09") == []


def test_current_member_with_ongoing_term_is_unchanged():
    # Padilla is current and his last term (to 2029) hasn't ended: unchanged.
    people = load_people()
    _, aff = build.build_tables(people, "2013-01-03", {"P000145"}, as_of="2026-11-23")
    assert aff[aff.bioguide_id == "P000145"].valid_to.max() == "2029-01-03"
