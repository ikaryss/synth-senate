"""Tests for the bios part.

Fixtures in tests/fixtures/bios/ are small MediaWiki API responses in the exact API
format (formatversion=2), with short articles that reproduce the cases found on real
senators: a normal article with an infobox, references, sub-sections and end matter
(T000001); no article yet on the requested date (T000002, like Moreno); a title that
was only a redirect (T000003, like Sheehy); an article unchanged since the requested
date (T000004).
"""

import json
import shutil
from urllib.parse import parse_qs, urlparse

import httpx
import pandas as pd
import pytest
from conftest import FIXTURES

from synth_senate.bios import build, collect
from synth_senate.bios.parse import NoRevision, parse_response, wikitext_to_plain
from synth_senate.common.checks import CheckFailed
from synth_senate.common.http import Downloader
from synth_senate.common.tables import read_table, write_table
from synth_senate.senators.build import SENATORS_SCHEMA

BIOS = FIXTURES / "bios"
TITLES = {
    "T000001": "Jane Example",
    "T000002": "John Newcomer",
    "T000003": "Sam Candidate",
    "T000004": "Pat Unchanged",
}


def fixture(name):
    return (BIOS / name).read_bytes()


@pytest.fixture
def with_senators(settings):
    """Write a small senators table into the temporary data folder."""
    rows = [
        {
            "bioguide_id": bid,
            "lis_id": f"S{i:03d}",
            "wikipedia_title": title,
            "first_name": title.split()[0],
            "last_name": title.split()[1],
            "full_name": title,
            "birthday": None,
            "gender": None,
        }
        for i, (bid, title) in enumerate(TITLES.items())
    ]
    path = settings.processed_dir("senators") / "senators.parquet"
    write_table(pd.DataFrame(rows), SENATORS_SCHEMA, path)
    return settings


# --- parse ---------------------------------------------------------------------------


def test_parse_normal_revision():
    rev = parse_response(fixture("T000001_asof_2023-12-31.json"))
    assert rev["revision_id"] == "1190000001"
    assert rev["timestamp"] == "2023-12-20T15:04:05Z"
    assert rev["page_title"] == "Jane Example"


@pytest.mark.parametrize(
    "name, reason",
    [
        ("T000002_asof_2023-12-31.json", "not created yet"),
        ("T000003_asof_2023-12-31.json", "redirect"),
    ],
)
def test_parse_no_biography(name, reason):
    with pytest.raises(NoRevision, match=reason):
        parse_response(fixture(name))


def test_parse_missing_page_and_api_error():
    missing = {"query": {"pages": [{"title": "Nobody", "missing": True}]}}
    with pytest.raises(NoRevision, match="does not exist"):
        parse_response(json.dumps(missing).encode())
    with pytest.raises(NoRevision, match="API error"):
        parse_response(json.dumps({"error": {"info": "maxlag"}}).encode())


def test_cleaning():
    wikitext = parse_response(fixture("T000001_asof_2023-12-31.json"))["wikitext"]
    text = wikitext_to_plain(wikitext)
    assert text.startswith("Jane Example (born March 1, 1960) is an American politician")
    # sub-sections (=== ... ===) are kept
    assert "Example served three terms in the House." in text
    assert "In 2018, Example was elected to the Senate." in text
    # end matter, references, templates, images, comments and categories are removed
    for gone in [
        "Official website",
        "Detroit Free Press",
        "cite",
        "Infobox",
        "{{",
        "[[",
        "<ref",
        "thumb",
        "needs a source",
        "Living people",
        "( ;",
    ]:
        assert gone not in text, gone


def test_cleaning_keeps_text_after_a_reference_with_a_template():
    wikitext = "Intro.<ref>{{cite news |title=A}}</ref> More text.\n\n== Career ==\nLater."
    text = wikitext_to_plain(wikitext)
    assert text.startswith("Intro. More text.")
    assert text.endswith("Later.") and "cite" not in text


# --- collect -------------------------------------------------------------------------


def test_revision_url():
    dated = parse_qs(urlparse(collect.revision_url("Jane Example", "2023-12-31")).query)
    assert dated["titles"] == ["Jane Example"]
    assert dated["rvstart"] == ["2023-12-31T23:59:59Z"] and dated["rvdir"] == ["older"]
    current = parse_qs(urlparse(collect.revision_url("Jane Example", None)).query)
    assert "rvstart" not in current


def test_version_dates_from_config(tmp_path):
    config = tmp_path / "project.yaml"
    config.write_text('bios:\n  version_dates: ["2024-06-30", "2023-12-31"]\n')
    assert collect.version_dates(config) == ["2024-06-30", "2023-12-31"]
    config.write_text("hf_repo: x\n")
    assert collect.version_dates(config) == []


def test_collect_downloads_dated_once_and_current_every_time(with_senators):
    settings, requests = with_senators, []
    by_title = {title: bid for bid, title in TITLES.items()}

    def handler(request):
        query = parse_qs(request.url.query.decode())
        bid = by_title[query["titles"][0]]
        name = collect.file_name(bid, query["rvstart"][0][:10] if "rvstart" in query else None)
        requests.append(name)
        if not (BIOS / name).exists():  # T000003_current isn't a fixture
            name = "T000002_asof_2023-12-31.json"
        return httpx.Response(200, content=fixture(name))

    with Downloader("t", 0, transport=httpx.MockTransport(handler), sleep=lambda s: None) as d:
        collect.collect(settings, ["2023-12-31"], downloader=d)
        collect.collect(settings, ["2023-12-31"], downloader=d)  # second run
    folder = settings.raw_dir("bios", "wikipedia")
    assert (folder / "T000001_asof_2023-12-31.json").exists()
    assert (folder / "manifest.jsonl").exists()
    assert requests.count("T000001_asof_2023-12-31.json") == 1  # past version: once
    assert requests.count("T000001_current.json") == 2  # current version: every run


# --- build ---------------------------------------------------------------------------


def copy_fixtures(settings, retrieved_at="2026-11-23T12:00:00Z"):
    folder = settings.raw_dir("bios", "wikipedia")
    folder.mkdir(parents=True)
    with (folder / "manifest.jsonl").open("w") as manifest:
        for path in sorted(BIOS.glob("*.json")):
            shutil.copy(path, folder / path.name)
            manifest.write(json.dumps({"file": path.name, "retrieved_at": retrieved_at}) + "\n")


def test_build(with_senators):
    settings = with_senators
    copy_fixtures(settings)
    build.build(settings)
    bios = read_table(settings.processed_dir("bios") / "bios.parquet")
    assert list(bios.columns) == build.BIOS_SCHEMA.names
    rows = {(r.bioguide_id, r.version_date) for r in bios.itertuples()}
    assert rows == {
        ("T000001", "2023-12-20"),  # as of 2023-12-31
        ("T000001", "2026-11-10"),  # current
        ("T000002", "2026-10-01"),  # current only: no article in 2023
        ("T000004", "2023-04-02"),  # same revision twice -> one row
    }  # T000003: only a redirect -> no row
    assert set(bios.source) == {"wikipedia"}
    assert bios.url.str.startswith("https://en.wikipedia.org/w/index.php?oldid=").all()


def test_build_fails_on_leakage(with_senators):
    raw = pd.DataFrame(
        [
            {
                "bioguide_id": "T000001",
                "source": "wikipedia",
                "version_date": "2024-01-05",  # after the requested date
                "text": "x",
                "url": "https://en.wikipedia.org/w/index.php?oldid=1",
                "revision_id": 1,
                "as_of": "2023-12-31",
                "retrieved_at": "2026-11-23T12:00:00Z",
            }
        ]
    )
    senators = collect.load_senators(with_senators)
    with pytest.raises(CheckFailed, match="after the requested date"):
        build.to_table(raw, senators)


def test_build_without_raw_files(with_senators):
    with pytest.raises(FileNotFoundError):
        build.build(with_senators)
