"""Offline regressions using small real Record excerpts and synthetic archives."""

import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import httpx
import pandas as pd
import pyarrow.parquet as pq
import pytest

from synth_senate.common.checks import CheckFailed
from synth_senate.common.http import Downloader, DownloadError
from synth_senate.speeches import build, collect, parse, store
from synth_senate.speeches.record import (
    Article,
    Member,
    parse_speeches,
    record_text,
    requested_material,
)

FIXTURE = Path(__file__).parent / "fixtures" / "speeches"
DATES = FIXTURE / "dates"
PACKAGE = "CREC-2013-01-03-v159"
RETRIEVED = "2026-11-25T12:00:00Z"
CANONICAL = {"R000146", "M000355"}


def transcript(body):
    return f"<pre>[Congressional Record Volume 163]\n[Senate]\n{body}</pre>"


def issue_zip(package=PACKAGE, *, changes=None, reverse=False):
    """Synthetic archive around small source member excerpts."""
    day = parse.package_date(package)
    files = {"mods.xml": (FIXTURE / "mods-excerpt.xml").read_bytes()}
    files.update({f"html/{p.name}": p.read_bytes() for p in FIXTURE.glob("CREC-2013-01-03-*.htm")})
    files["html/aggregate.htm"] = b"not an article"
    files["pdf/unused-house-pages.pdf"] = b"not needed"
    if day != "2013-01-03":
        printed = date.fromisoformat(day).strftime("%A, %B %-d, %Y")
        files = {
            name.replace("2013-01-03", day): data.replace(b"2013-01-03", day.encode())
            .replace(b"Thursday, January 3, 2013", printed.encode())
            .replace(b"THURSDAY, JANUARY 3, 2013", printed.upper().encode())
            for name, data in files.items()
        }
    files.update(changes or {})
    target = io.BytesIO()
    with ZipFile(target, "w", ZIP_DEFLATED) as archive:
        for name, data in reversed(list(files.items())) if reverse else files.items():
            archive.writestr(f"{package}/{name}", data)
    return target.getvalue()


def install_lookups(settings, ids=CANONICAL, *, valid_to="2100-01-01"):
    out = settings.processed_dir("senators")
    out.mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"bioguide_id": sorted(ids)}).to_parquet(out / "senators.parquet")
    pd.DataFrame(
        {
            "bioguide_id": sorted(ids),
            "valid_from": "2000-01-01",
            "valid_to": valid_to,
            "state": "XX",
            "party": "D",
            "caucus": "D",
        }
    ).to_parquet(out / "affiliations.parquet")
    votes = settings.processed_dir("votes")
    votes.mkdir(parents=True, exist_ok=True)
    # A real unused roll call, matching tests/fixtures/votes/vote_113_1_00238.xml.
    pd.DataFrame(
        {"congress": [113], "session": [1], "roll_number": [238], "vote_date": ["2013-11-19"]}
    ).to_parquet(votes / "rollcalls.parquet")


def mock_source(
    settings,
    packages=None,
    *,
    zip_body=None,
    discovery_status=200,
    archive_days=None,
    archive_status=200,
    floor_xml=None,
):
    """Source mocks still exercise the shared Downloader and its validation hook."""
    packages = packages or {PACKAGE: issue_zip()}
    calls = []
    sitemap = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(
            f"<url><loc>https://www.govinfo.gov/app/details/{p}</loc></url>" for p in packages
        )
        + "</urlset>"
    )

    def respond(request):
        calls.append(str(request.url))
        assert request.headers["user-agent"] == settings.user_agent
        if "sitemap" in request.url.path:
            return httpx.Response(discovery_status, text=sitemap)
        if str(request.url) == collect.ARCHIVE_URL:
            if archive_status != 200:
                return httpx.Response(archive_status, text="Unauthorized")
            return httpx.Response(
                200,
                text="".join(
                    f"CREC-{day}/"
                    for day in (archive_days or [parse.package_date(p) for p in packages])
                ),
            )
        if request.url.path.endswith(".zip"):
            package = request.url.path.rsplit("/", 1)[-1].removesuffix(".zip")
            if package not in packages:
                return httpx.Response(404)
            return httpx.Response(200, content=zip_body or packages[package])
        if request.url.path.endswith("_Senate_Floor.xml"):
            return httpx.Response(200, text=floor_xml) if floor_xml else httpx.Response(404)
        if request.url.path.endswith("mods.xml"):
            package = request.url.path.split("/")[-2]
            with ZipFile(io.BytesIO(packages[package])) as archive:
                return httpx.Response(200, content=archive.read(f"{package}/mods.xml"))
        raise AssertionError(f"Unexpected source request: {request.url}")

    downloader = Downloader(
        settings.user_agent, 0, max_retries=0, transport=httpx.MockTransport(respond)
    )
    return downloader, calls


def collected(settings, packages=None, *, start="2013-01-03", end="2013-01-03"):
    install_lookups(settings)
    with mock_source(settings, packages)[0] as downloader:
        return collect.collect(settings, start, end, downloader=downloader)


def zip_articles(archive, package, vote_dates=None):
    """Dated articles of a synthetic issue ZIP, parsed the way build does."""
    xml = archive.read(f"{package}/mods.xml").decode("utf-8-sig")
    html = {
        name.rsplit("/", 1)[1].removesuffix(".htm"): archive.read(name).decode("utf-8-sig")
        for name in archive.namelist()
        if name.startswith(f"{package}/html/CREC-")
    }
    return parse.source_articles(xml, package, html, None, vote_dates)


def zip_turns(archive, package, vote_dates=None):
    for article in sorted(zip_articles(archive, package, vote_dates), key=lambda a: a.granule_id):
        html = archive.read(f"{package}/html/{article.granule_id}.htm").decode("utf-8-sig")
        yield from parse.article_turns(html, article)


def rewrite_saved_member(folder, name, data):
    """Change one saved member without updating the manifest (simulates corruption)."""
    members = store.read(folder)
    members[name] = data
    with ZipFile(folder / store.BUNDLE, "w") as bundle:
        for key, value in members.items():
            bundle.writestr(key, value)


def metadata(package):
    return (DATES / f"{package}.mods-excerpt.xml").read_text()


def adjournment_mods():
    """Classify the synthetic closing article rather than changing a real fixture."""
    root = ET.fromstring((FIXTURE / "mods-excerpt.xml").read_text())
    ns = {"m": "http://www.loc.gov/mods/v3"}
    for item in root.findall("m:relatedItem[@type='constituent']", ns):
        if item.findtext("m:extension/m:accessId", namespaces=ns).endswith("PgS9-2"):
            item.find("m:extension/m:subGranuleClass", ns).text = "ADJOURNMENT"
            item.find("m:titleInfo/m:title", ns).text = "ADJOURNMENT SINE DIE"
    return ET.tostring(root, encoding="utf-8")


def renditions(package):
    return {p.stem: p.read_text() for p in DATES.glob(f"{package}-*.htm")}


def small_pdf(text):
    """Valid synthetic PDF; avoids embedding a large font solely to test a date."""
    commands = ["BT /F1 10 Tf 20 780 Td"]
    for line in text.splitlines():
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"({escaped}) Tj 0 -14 Td")
    stream = ("\n".join(commands) + "\nET").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, value in enumerate(objects, 1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode() + value + b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        output.extend(f"{offset:010d} 00000 n \n".encode())
    output.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(output)


def test_real_members_parse_deterministically_and_exclude_roles():
    with ZipFile(io.BytesIO(issue_zip())) as archive:
        assert len(zip_articles(archive, PACKAGE)) == 3
        rows = list(zip_turns(archive, PACKAGE))
    with ZipFile(io.BytesIO(issue_zip(reverse=True))) as archive:
        assert list(zip_turns(archive, PACKAGE)) == rows
    assert len(rows) == 6
    assert rows[0]["bioguide_id"] == "R000146"
    assert rows[-1]["bioguide_id"] == "M000355"
    assert "welcome everybody back" in rows[-1]["speech"]
    assert all("The legislative clerk read as follows" not in r["speech"] for r in rows)


def test_identity_and_calendar_corrections_preserve_stable_source_ids():
    with ZipFile(io.BytesIO(issue_zip())) as archive:
        row = next(zip_turns(archive, PACKAGE))
    known = parse.table_row(row, CANONICAL, RETRIEVED)
    changed = parse.table_row({**row, "date": "2013-01-04"}, set(), RETRIEVED)
    assert known["speech_id"] == changed["speech_id"]
    assert changed["bioguide_id"] is None
    assert changed["speech_date"] == "2013-01-04"


def test_unknown_speakers_roles_and_indented_quotations_are_boundaries():
    member = Member("Mr. THUNE", "John Thune", "T000250", "SD", "R")
    article = Article("2016-11-16", "CREC-2016-11-16-pt1-PgS1", "Test", "", "url", (member,))
    rows, unresolved = parse_speeches(
        transcript(
            "  Mr. THUNE. Known.\n       Mr. MYSTERY. Quoted.\n"
            "  Mrs. Manager DEMINGS. A House manager.\n"
            "  Mr. MYSTERY. Unknown.\n  The PRESIDING OFFICER. Stop.\n"
        ),
        article,
    )
    assert rows[0]["speech"] == "Known. Mr. MYSTERY. Quoted."
    assert unresolved[0]["speech"] == "Unknown."
    assert [r["turn_index"] for r in rows + unresolved] == [1, 2]


def test_ambiguous_surnames_remain_unresolved():
    members = (
        Member("Mr. SCOTT of Florida", "Rick Scott", "S001217", "FL", "R"),
        Member("Mr. SCOTT of South Carolina", "Tim Scott", "S001184", "SC", "R"),
    )
    article = Article("2016-11-16", "CREC-2016-11-16-pt1-PgS1", "Test", "", "url", members)
    rows, unresolved = parse_speeches(
        transcript("  Mr. SCOTT of Florida. One.\n  Mr. SCOTT. Two.\n"), article
    )
    assert rows[0]["bioguide_id"] == "S001217"
    assert not unresolved[0]["bioguide_id"]


@pytest.mark.parametrize("indent", ["", "  "])
def test_inserted_documents_stop_a_turn_and_preserve_later_turn_ids(indent):
    article = Article(
        "2016-11-16",
        "CREC-2016-11-16-pt1-PgS1",
        "Test",
        "",
        "url",
        (Member("Mr. THUNE", "John Thune", "T000250", "SD", "R"),),
    )
    rows, _ = parse_speeches(
        transcript(
            "  Mr. THUNE. My remarks before insertion.\n"
            + indent
            + "There being no objection, the material was ordered to be printed in the\n"
            "Record, as follows:\n       INSERTED SPENDING LIST\n     unrelated document contents\n"
            "  Mr. THUNE. My next spoken remarks.\n"
        ),
        article,
    )
    assert [r["speech"] for r in rows] == [
        "My remarks before insertion.",
        "My next spoken remarks.",
    ]
    assert [r["turn_index"] for r in rows] == [1, 2]


def test_metadata_requires_authoritative_matching_dates():
    xml = (FIXTURE / "mods-excerpt.xml").read_text()
    assert parse.metadata_articles(xml, PACKAGE)
    with pytest.raises(ValueError, match="date"):
        parse.metadata_articles(re.sub(r"<dateIssued[^>]*>.*?</dateIssued>", "", xml), PACKAGE)
    with pytest.raises(ValueError, match="date"):
        parse.metadata_articles(xml, "CREC-2013-01-04")


def test_printed_calendar_date_overrides_metadata():
    xml = (
        (FIXTURE / "mods-excerpt.xml")
        .read_text()
        .replace("<granuleDate>2013-01-03</granuleDate>", "<granuleDate>2013-01-04</granuleDate>")
    )
    with ZipFile(io.BytesIO(issue_zip(changes={"mods.xml": xml.encode()}))) as archive:
        rows = list(zip_turns(archive, PACKAGE))
    assert {r["date"] for r in rows} == {"2013-01-03"}
    assert all(r["package_id"] == PACKAGE for r in rows)


def test_real_misordered_mods_selects_the_first_printed_page():
    package = "CREC-2013-03-19"
    xml = metadata(package)
    assert parse.metadata_articles(xml, package)[0].granule_id.endswith("PgS1965")
    assert parse.date_candidates(xml, package) == {"pt1": [f"{package}-pt1-PgS1913"]}
    assert parse.calendar_dates(xml, package, renditions(package)) == {"pt1": "2013-03-19"}


def test_real_books_have_independent_calendar_dates():
    package = "CREC-2017-02-06"
    assert parse.calendar_dates(metadata(package), package, renditions(package)) == {
        "pt1": "2017-02-06",
        "pt2": "2017-02-07",
        "pt3": "2017-02-08",
    }
    package = "CREC-2022-12-20"
    assert parse.calendar_dates(metadata(package), package, renditions(package)) == {
        "pt1": "2022-12-20",
        "pt2": "2022-12-20",
        "pt3": "2022-12-20",
    }


@pytest.mark.parametrize(
    ("name", "day"),
    [
        ("CREC-2013-09-24-pt2-PgS-FrontMatter-4.htm", "2013-09-24"),
        ("CREC-2013-12-11-pt2-PgS-FrontMatter-3.htm", "2013-12-12"),
    ],
)
def test_real_joined_mastheads(name, day):
    assert parse.printed_calendar_date((DATES / name).read_text()) == day


def test_truncated_html_year_requires_independent_printed_pdf_evidence():
    package = "CREC-2013-04-08"
    html = renditions(package)
    assert parse.printed_calendar_date(next(iter(html.values()))) is None
    with pytest.raises(ValueError, match="Missing or conflicting printed date"):
        parse.calendar_dates(metadata(package), package, html)
    text = (DATES / f"{package}-pt1-PgS2439.pdf.txt").read_text()
    assert parse.printed_date_from_text(text) == "2013-04-08"
    assert parse.calendar_dates(metadata(package), package, html, {"pt1": text}) == {
        "pt1": "2013-04-08"
    }


@pytest.mark.parametrize(
    "body",
    [
        "Senate\n(Legislative day of Monday, February 6, 2017)\n",
        "  Mr. REID. I submit yesterday's letter.\n"
        "Vol. 163 WASHINGTON, TUESDAY, FEBRUARY 7, 2017 No. 20\n",
        "  The Senate met at noon.\nSenate\nTuesday, February 7, 2017\n",
        "WASHINGTON, TUESDAY, FEBRUARY 7, 2017\n",
        "Mr. REID. Yesterday was Tuesday, February 7, 2017.\n",
    ],
)
def test_headers_legislative_dates_and_quotations_are_not_calendar_evidence(body):
    assert parse.printed_calendar_date(transcript(body)) is None


@pytest.mark.parametrize(
    "heading",
    [
        "Senate\nTuesday, February 7, 2017\n",
        "SENATE—TUESDAY, FEBRUARY 7, 2017\n",
        "Vol. 163 WASHINGTON, TUESDAY, FEBRUARY 7, 2017 No. 20--Part II\n",
        "Vol. 163 WASHINGTON, TUESDAY, FEBRUARY 7, 2017 No. 20—Part II\n",
        "Vol. 163\n\nWASHINGTON, TUESDAY, FEBRUARY 7, 2017\n\nNo. 20--Book II\n",
    ],
)
def test_structural_printed_headings(heading):
    assert parse.printed_calendar_date(transcript(heading)) == "2017-02-07"


def test_printed_dates_reject_bad_weekdays_and_conflicting_headings():
    with pytest.raises(ValueError, match="weekday"):
        parse.printed_calendar_date(transcript("Senate\nMonday, February 7, 2017\n"))
    with pytest.raises(ValueError, match="Conflicting printed Senate dates"):
        parse.printed_calendar_date(
            transcript(
                "Vol. 163 WASHINGTON, TUESDAY, FEBRUARY 7, 2017 No. 20\n"
                "Senate\nWednesday, February 8, 2017\n"
            )
        )


def test_branded_200_error_page_is_not_a_transcript():
    with pytest.raises(ValueError):
        record_text("<html>Page not found | GovInfo</html>")


def test_collect_extracts_only_used_members_and_records_exact_provenance(settings):
    collected(settings)
    folder = settings.raw_dir("speeches", "govinfo", PACKAGE)
    records = [json.loads(line) for line in (folder / "manifest.jsonl").read_text().splitlines()]
    assert records
    members = store.read(folder)
    with ZipFile(io.BytesIO(issue_zip())) as archive:
        for row in records:
            data = members[row["file"]]
            assert data == archive.read(row["member_path"])
            assert row["archive_url"] == f"https://www.govinfo.gov/content/pkg/{PACKAGE}.zip"
            assert row["bytes"] == len(data)
            assert row["sha256"] == hashlib.sha256(data).hexdigest()
            assert row["retrieved_at"].endswith("Z")
    # One members.zip per issue, next to its manifest; the GovInfo ZIP is not kept.
    assert sorted(p.name for p in folder.iterdir()) == [
        "issue.json",
        "manifest.jsonl",
        "members.zip",
    ]
    assert [p.name for p in settings.data_dir.rglob("*.zip")] == ["members.zip"]
    assert len([name for name in members if name.startswith("html/")]) == 4
    assert "html/aggregate.htm" not in members
    assert "pdf/unused-house-pages.pdf" not in members


def test_second_collect_refreshes_lists_without_downloading_content(settings):
    install_lookups(settings)
    downloader, calls = mock_source(settings)
    with downloader:
        collect.collect(settings, "20130103", "20130103", downloader=downloader)
        first = list(calls)
        report = collect.collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
    assert len([u for u in calls if u.endswith(".zip")]) == 1
    assert len(calls) > len(first)
    assert all("sitemap" in u or u == collect.ARCHIVE_URL for u in calls[len(first) :])
    assert report["start"] == "2013-01-03" and report["end"] == "2013-01-03"


@pytest.mark.parametrize("body", [b"<html>Page not found | GovInfo</html>", b"PK\x03\x04truncated"])
def test_collect_rejects_bad_200_zip_before_caching(settings, body):
    install_lookups(settings)
    downloader, _ = mock_source(settings, zip_body=body)
    with downloader, pytest.raises(DownloadError, match="Incomplete"):
        collect.collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
    assert not list(settings.data_dir.rglob("*.zip"))


def test_discovery_404_is_a_download_error(settings):
    install_lookups(settings)
    downloader, _ = mock_source(settings, discovery_status=404)
    with downloader, pytest.raises(DownloadError, match="discovery"):
        collect.collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)


def test_build_writes_only_exact_schema_with_real_nulls(settings):
    collected(settings)
    path = build.build(settings)
    table = pq.read_table(path)
    assert table.schema.remove_metadata() == build.SCHEMA
    assert table.num_rows == 6
    assert table.column("mentioned_measure_ids").null_count == 6
    assert table.column("bioguide_id").null_count == 0
    assert list(path.parent.iterdir()) == [path]
    previous = path.read_bytes()
    assert build.build(settings).read_bytes() == previous


def test_unknown_canonical_ids_remain_null(settings):
    collected(settings)
    install_lookups(settings, ids={"M000355"})
    table = pq.read_table(build.build(settings))
    assert table.num_rows == 6
    assert table.column("bioguide_id").null_count == 4


def test_failed_validation_preserves_previous_output_and_sources(settings):
    collected(settings)
    path = build.build(settings)
    previous = path.read_bytes()
    folder = settings.raw_dir("speeches", "govinfo", PACKAGE)
    rewrite_saved_member(folder, "html/CREC-2013-01-03-pt1-PgS6-3.htm", b"corrupted")
    with pytest.raises(CheckFailed, match="checksum"):
        build.build(settings)
    assert path.read_bytes() == previous
    assert (folder / store.BUNDLE).exists()


def test_build_keeps_every_saved_source(settings):
    collected(settings)
    folder = settings.raw_dir("speeches", "govinfo", PACKAGE)
    index = settings.raw_dir("speeches", "govinfo-index")
    before = {path.name: path.read_bytes() for path in folder.iterdir()}
    lists = sorted(path.name for path in index.iterdir())
    first = build.build(settings).read_bytes()
    assert {path.name: path.read_bytes() for path in folder.iterdir()} == before
    assert sorted(path.name for path in index.iterdir()) == lists
    # The saved sources alone rebuild the same table.
    assert build.build(settings).read_bytes() == first


def test_future_content_fails_before_write(settings):
    collected(settings)
    manifest = settings.raw_dir("speeches", "govinfo", PACKAGE) / "manifest.jsonl"
    rows = [json.loads(line) for line in manifest.read_text().splitlines()]
    for row in rows:
        row["retrieved_at"] = "2012-12-31T12:00:00Z"
    manifest.write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(CheckFailed, match="after retrieval"):
        build.build(settings)
    assert not (settings.processed_dir("speeches") / "speeches.parquet").exists()


def test_top_up_build_reads_all_cached_issues(settings):
    collected(settings)
    assert pq.read_table(build.build(settings)).num_rows == 6
    package = "CREC-2013-01-04"
    collected(settings, {package: issue_zip(package)}, start="2013-01-04", end="2013-01-04")
    table = pq.read_table(build.build(settings))
    assert table.num_rows == 12
    assert set(table.column("speech_date").to_pylist()) == {"2013-01-03", "2013-01-04"}


def test_package_aliases_parse_each_granule_once_using_generic_package(settings):
    generic = "CREC-2013-01-03"
    collected(settings, {PACKAGE: issue_zip(), generic: issue_zip(generic)})
    table = pq.read_table(build.build(settings))
    assert table.num_rows == 6
    assert all(v.startswith(generic + ":") for v in table.column("speech_id").to_pylist())


def test_build_rejects_incomplete_collection(settings):
    collected(settings)
    path = settings.raw_dir("speeches", "collection.json")
    report = json.loads(path.read_text())
    report["complete"] = False
    path.write_text(json.dumps(report))
    with pytest.raises(CheckFailed, match="incomplete"):
        build.build(settings)


@pytest.mark.parametrize(
    ("closing", "expected"),
    [
        ("the Senate (at 8 p.m.) adjourned until Saturday, January 5, 2013.", "2013-01-03"),
        ("the Senate (at 2:05 a.m.) adjourned until Saturday, January 5, 2013.", "2013-01-04"),
        ("the Senate (at 2:05\na.m.) adjourned until Saturday, January 5, 2013.", "2013-01-04"),
        (
            "the Senate (at 1:05 p.m., Friday, January 4, 2013) adjourned until Monday.",
            "2013-01-04",
        ),
    ],
)
def test_sitting_date_is_latest_proven_day_and_excludes_next_convening(closing, expected):
    texts = ["The Senate met at 10 a.m.", closing]
    assert parse.sitting_end_date("2013-01-03", texts) == expected


def test_official_overnight_rollcall_dates_go_into_the_table_itself(settings):
    name = "html/CREC-2013-01-03-pt1-PgS6-3.htm"
    html = (
        (FIXTURE / Path(name).name)
        .read_text()
        .replace("</pre>", "[Rollcall Vote No. 2 Leg.]\n</pre>")
    )
    install_lookups(settings)
    pd.DataFrame(
        {"congress": [113], "session": [1], "roll_number": [2], "vote_date": ["2013-01-04"]}
    ).to_parquet(settings.processed_dir("votes") / "rollcalls.parquet")
    with mock_source(settings, {PACKAGE: issue_zip(changes={name: html.encode()})})[
        0
    ] as downloader:
        collect.collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
    table = pq.read_table(build.build(settings))
    assert table.num_rows == 6
    assert set(table.column("speech_date").to_pylist()) == {"2013-01-04"}
    assert all(PACKAGE in value for value in table.column("speech_id").to_pylist())


def test_unmapped_recorded_rollcall_cannot_silently_get_an_earlier_date():
    with pytest.raises(ValueError, match="official vote date"):
        parse.sitting_end_date(
            "2013-01-03",
            ["[Rollcall Vote No. 2 Leg.]"],
            vote_dates={(113, 1, 1): "2013-01-03"},
        )


def test_speech_mentions_of_midnight_and_future_dates_do_not_date_the_sitting():
    text = "Mr. REID. After midnight we may adjourn. On Friday, January 4, 2013, I will return."
    assert parse.sitting_end_date("2013-01-03", [text]) == "2013-01-03"


def test_pdf_fallback_member_is_saved_unchanged_and_verified(settings, tmp_path):
    package = "CREC-2013-04-08"
    granule = package + "-pt1-PgS2439"
    pdf = small_pdf(
        "Vol. 159 WASHINGTON, MONDAY, APRIL 8, 2013 No. 45\nSenate\nMONDAY, APRIL 8, 2013"
    )
    source = tmp_path / "source.zip"
    with ZipFile(source, "w", ZIP_DEFLATED) as archive:
        archive.writestr(package + "/mods.xml", metadata(package))
        archive.writestr(package + "/html/" + granule + ".htm", renditions(package)[granule])
        archive.writestr(package + "/pdf/" + granule + ".pdf", pdf)
    folder = settings.raw_dir("speeches", "govinfo", package)
    collect.extract_issue(source, package, folder, RETRIEVED)
    name = "pdf/" + granule + ".pdf"
    assert store.read(folder)[name] == pdf
    records = [json.loads(line) for line in (folder / "manifest.jsonl").read_text().splitlines()]
    assert (
        next(row for row in records if row["file"] == name)["sha256"]
        == hashlib.sha256(pdf).hexdigest()
    )
    assert collect.source_complete(folder)
    rewrite_saved_member(folder, name, b"corrupted PDF")
    assert not collect.source_complete(folder)


def test_unproven_duplicate_long_speeches_fail_before_write(settings):
    speech = "This is the same substantive speech in two unrelated articles. " * 20
    changes = {
        "html/CREC-2013-01-03-pt1-PgS6-3.htm": transcript("  Mr. McCONNELL. " + speech).encode(),
        "html/CREC-2013-01-03-pt1-PgS9-2.htm": transcript("  Mr. McCONNELL. " + speech).encode(),
    }
    collected(settings, {PACKAGE: issue_zip(changes=changes)})
    with pytest.raises(CheckFailed, match="Duplicate long speech"):
        build.build(settings)
    assert not (settings.processed_dir("speeches") / "speeches.parquet").exists()
    assert (settings.raw_dir("speeches", "govinfo", PACKAGE) / store.BUNDLE).exists()


def test_speech_outside_published_senate_service_fails(settings):
    collected(settings)
    install_lookups(settings, valid_to="2013-01-03")
    with pytest.raises(CheckFailed, match="outside Senate service"):
        build.build(settings)


def test_real_mods_proves_umbrella_and_individual_statement_share_printed_pages():
    package = "CREC-2015-01-07"
    xml = (FIXTURE / f"{package}.mods-excerpt.xml").read_text()
    articles = parse.metadata_articles(xml, package)
    assert {a.granule_id for a in articles} == {package + "-pt1-PgS60", package + "-pt1-PgS61-2"}
    primary = parse.primary_articles(xml, articles)
    assert [a.granule_id for a in primary] == [package + "-pt1-PgS60"]
    # The individual article is genuine content when the umbrella is unavailable.
    child = [a for a in articles if a.category == "SSTATEMENTSIND"]
    assert parse.primary_articles(xml, child) == child


def test_archive_day_already_printed_in_prior_book_needs_no_fallback_request(settings):
    install_lookups(settings)
    changes = {
        f"html/{path.name}": path.read_bytes()
        .replace(b"Thursday, January 3, 2013", b"Friday, January 4, 2013")
        .replace(b"THURSDAY, JANUARY 3, 2013", b"FRIDAY, JANUARY 4, 2013")
        for path in FIXTURE.glob("CREC-2013-01-03-*.htm")
    }
    downloader, calls = mock_source(
        settings, {PACKAGE: issue_zip(changes=changes)}, archive_days=["2013-01-03", "2013-01-04"]
    )
    with downloader:
        report = collect.collect(settings, "2013-01-03", "2013-01-04", downloader=downloader)
    assert len([url for url in calls if url.endswith(".zip")]) == 1
    day = next(row for row in report["packages"] if row["package_id"] == "CREC-2013-01-04")
    assert day["status"] == "covered" and day["covered_by"] == [PACKAGE]
    assert report["complete"]


def test_top_up_downloads_only_new_issues_and_rebuilds_from_all_saved_sources(settings):
    collected(settings)
    # The existing Parquet must never become input to the next build.
    build.build(settings)
    package = "CREC-2013-01-04"
    downloader, calls = mock_source(settings, {PACKAGE: issue_zip(), package: issue_zip(package)})
    with downloader:
        collect.collect(settings, "2013-01-04", "2013-01-04", downloader=downloader)
    assert [url for url in calls if url.endswith(".zip")] == [
        f"https://www.govinfo.gov/content/pkg/{package}.zip"
    ]
    table = pq.read_table(build.build(settings))
    assert table.num_rows == 12
    assert set(table.column("speech_date").to_pylist()) == {"2013-01-03", "2013-01-04"}


def test_senate_issue_with_speaker_metadata_but_zero_turns_cannot_pass(settings, caplog):
    changes = {
        f"html/{path.name}": transcript(
            "No identifiable speaker appears in this rendition."
        ).encode()
        for path in FIXTURE.glob("CREC-2013-01-03-*.htm")
        if "PgS6-3" in path.name or "PgS9-2" in path.name
    }
    collected(settings, {PACKAGE: issue_zip(changes=changes)})
    with pytest.raises(CheckFailed, match="speakers but zero turns"):
        build.build(settings)
    assert "ZERO turns" in caplog.text
    assert (settings.raw_dir("speeches", "govinfo", PACKAGE) / store.BUNDLE).exists()


def test_manifest_path_traversal_is_rejected(settings, tmp_path):
    collected(settings)
    target = tmp_path / "must-keep.txt"
    target.write_text("unrelated contents")
    manifest = settings.raw_dir("speeches", "govinfo", PACKAGE) / "manifest.jsonl"
    rows = [json.loads(line) for line in manifest.read_text().splitlines()]
    rows[0]["file"] = "../../must-keep.txt"
    manifest.write_text("".join(json.dumps(row) + "\n" for row in rows))
    with pytest.raises(CheckFailed, match="Unsafe speech source path"):
        build.build(settings)
    assert target.read_text() == "unrelated contents"


def test_requested_insertion_without_editorial_formula_keeps_request_only():
    article = Article(
        "2016-11-16",
        "CREC-2016-11-16-pt1-PgS1",
        "Test",
        "",
        "url",
        (Member("Mr. THUNE", "John Thune", "T000250", "SD", "R"),),
    )
    request = "I ask unanimous consent to include in the Record the following statement."
    rows, _ = parse_speeches(
        transcript(
            "  Mr. THUNE. " + request + "\n\n"
            "       INSERTED DOCUMENT\n     These are not the senator's spoken remarks.\n"
        ),
        article,
    )
    assert [row["speech"] for row in rows] == [request]


INSERTIONS = FIXTURE / "insertions"


@pytest.mark.parametrize(
    ("granule", "label", "bioguide", "kept", "dropped", "ending"),
    [
        # Material to be printed "at the conclusion of my remarks": the remarks go on.
        (
            "CREC-2015-04-23-pt1-PgS2363-2",
            "Mr. LEAHY",
            "L000174",
            "We all know that Loretta Lynch is eminently qualified",
            "From the Guardian",
            "I yield the floor.",
        ),
        # An indented quotation inside the remarks stays.
        (
            "CREC-2013-06-13-pt1-PgS4450-2",
            "Ms. HIRONO",
            "H001042",
            "I don't want to punish these immigrants.",
            "Fact Sheet about Immigrant Taxpayers",
            "with dignity and forgiveness.",
        ),
        # Letters or an article printed indented after the remarks, without a formula.
        (
            "CREC-2019-12-05-pt1-PgS6890",
            "Mr. WYDEN",
            "W000779",
            "I hope my colleagues in the Senate will join us",
            "Dear Ranking Member",
            "retirement outcomes for all Americans.",
        ),
        (
            "CREC-2013-11-06-pt1-PgS7871",
            "Mr. LEAHY",
            "L000174",
            "The intelligence community faces a trust deficit",
            "From the Washington Post",
            "holding its own accountable.",
        ),
        # The document is printed indented right after the request.
        (
            "CREC-2024-03-05-pt1-PgS1104-2",
            "Mrs. MURRAY",
            "M001111",
            "at the appropriate place the following statement",
            "I certify",
            "of the Standing Rules of the Senate.",
        ),
        (
            "CREC-2020-12-16-pt1-PgS7544",
            "Mr. CARDIN",
            "C000141",
            "today I introduced the Progressive",
            "Be it enacted",
            "appear in the Record following these remarks.",
        ),
        # "The material follows:" starts the material.
        (
            "CREC-2018-06-21-pt1-PgS4340-2",
            "Mr. NELSON",
            "N000032",
            "from Mona Wadsworth, a Florida constituent",
            "Until my memory begins to fail me",
            "be printed in the Record.",
        ),
        # The request ends the remarks; "So ordered." and then the bill text follow.
        (
            "CREC-2021-04-19-pt1-PgS2013",
            "Mr. MENENDEZ",
            "M000639",
            "I rise today to speak on the United",
            "Be it enacted",
            "I yield the floor and note the absence of a quorum.",
        ),
        # A sentence continued on the next printed page stays one paragraph.
        (
            "CREC-2025-11-18-pt1-PgS8198-2",
            "Mr. RISCH",
            "R000584",
            "is available to all Senators in the office of the Foreign Relations",
            "Defense Security",
            "room SD-423.",
        ),
    ],
)
def test_requested_material_is_cut_where_it_starts(granule, label, bioguide, kept, dropped, ending):
    member = Member(label, "Name", bioguide, "XX", "X")
    article = Article(
        parse.package_date(granule.split("-pt")[0]), granule, "", "", "url", (member,)
    )
    rows, _ = parse_speeches((INSERTIONS / f"{granule}.htm").read_text(), article)
    (row,) = [row for row in rows if kept in row["speech"]]
    assert row["bioguide_id"] == bioguide
    assert dropped not in row["speech"]
    assert row["speech"].endswith(ending)


@pytest.mark.parametrize(
    "boundary",
    [
        "  There being no objection the text of the bill was ordered to be printed in\n"
        "the Record, as follows:",
        "  The bill (S. 717) was ordered to be engrossed for a third reading, was read\n"
        "the third time, and passed, as follows:",
        "  So ordered.",
    ],
)
def test_record_wordings_that_end_a_turn(boundary):
    member = Member("Mr. THUNE", "John Thune", "T000250", "SD", "R")
    article = Article("2016-11-16", "CREC-2016-11-16-pt1-PgS1", "Test", "", "url", (member,))
    rows, _ = parse_speeches(
        transcript(
            "  Mr. THUNE. I ask unanimous consent that the text of the bill be printed.\n"
            + boundary
            + "\n  S. 717\n  Be it enacted by the Senate and House of Representatives.\n"
        ),
        article,
    )
    assert [row["speech"] for row in rows] == [
        "I ask unanimous consent that the text of the bill be printed."
    ]


def test_requested_material_lines():
    request = "I ask that the letter be printed in the Record at the end of my remarks."
    quote = ["       A quoted passage the senator reads", "     aloud during the speech."]
    letter = ["                                   Senate Office,", "     Dear Senator:"]
    # Remarks continue after an indented quotation: nothing is cut.
    assert requested_material([request, *quote, "  More remarks."]) is None
    # The letter printed after the remarks is cut; the remarks stay.
    lines = [request, "  More remarks.", "", *letter]
    assert requested_material(lines) == 3
    # Without "at the end of my remarks", the document follows the request at once.
    assert requested_material(["I ask that the letter be printed in the Record.", *letter]) == 1
    # Without a request, indented text at the end is the speaker's quotation.
    assert requested_material(["My remarks.", *quote]) is None


def test_handed_in_statements_keep_the_sittings_end_date():
    xml = (FIXTURE / "mods-excerpt.xml").read_text()
    html = {path.stem: path.read_text() for path in FIXTURE.glob("CREC-2013-01-03-*.htm")}
    opening = "CREC-2013-01-03-pt1-PgS1"
    html[opening] = html[opening].replace("</pre>", "  The Senate met at noon.\n</pre>")
    later = "CREC-2013-01-03-pt1-PgS9-2"
    html[later] = html[later].replace(
        "</pre>",
        "  The result was announced--yeas 60, nays 40, as follows:\n"
        "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n"
        "  The Senate (at 2:05 a.m.) adjourned until tomorrow.\n</pre>",
    )
    # A tribute printed before the vote has no presiding-officer or clerk line:
    # its place in the Record doesn't show that it was handed in before the vote.
    tribute = "CREC-2013-01-03-pt1-PgS6-3"
    html[tribute] = transcript("  Mr. REID. Mr. President, today I recognize a retiring aide.\n")
    articles = parse.source_articles(xml, PACKAGE, html, vote_dates={(113, 1, 2): "2013-01-03"})
    assert {a.granule_id: a.date for a in articles}[tribute] == "2013-01-04"


def test_rollcall_lookup_handles_early_january_in_the_previous_congress():
    assert (
        parse.sitting_end_date(
            "2021-01-02",
            ["[Rollcall Vote No. 1 Leg.]"],
            vote_dates={(116, 2, 1): "2021-01-02"},
        )
        == "2021-01-02"
    )


@pytest.mark.parametrize(
    ("sine_die", "extra", "floor_day", "scheduled", "complete"),
    [
        (True, "", "2013-01-04", "January 5, 2013", True),
        (False, "", "2013-01-04", "January 5, 2013", False),
        (True, "<actions>Proceedings</actions>", "2013-01-04", "January 5, 2013", False),
        (True, "", "2013-01-03", "January 5, 2013", False),
        (True, "", "2013-01-04", "January 3, 2013", False),
    ],
)
def test_missing_archive_issue_requires_two_sources_proving_no_sitting(
    settings, sine_die, extra, floor_day, scheduled, complete
):
    name = "html/CREC-2013-01-03-pt1-PgS9-2.htm"
    closing = "the Senate, at 11:25 p.m., adjourned " + (
        "sine die." if sine_die else "until tomorrow."
    )
    html = (FIXTURE / Path(name).name).read_text().replace("</pre>", closing + "\n</pre>")
    floor = (
        "<floor_activity><date_iso_8601>" + floor_day + "</date_iso_8601>"
        "<convsched>The Senate is scheduled to reconvene "
        + scheduled
        + ".</convsched>"
        + extra
        + "</floor_activity>"
    )
    install_lookups(settings)
    downloader, _ = mock_source(
        settings,
        {PACKAGE: issue_zip(changes={name: html.encode(), "mods.xml": adjournment_mods()})},
        archive_days=["2013-01-03", "2013-01-04"],
        floor_xml=floor,
    )
    with downloader:
        if not complete:
            with pytest.raises(DownloadError, match="Incomplete"):
                collect.collect(settings, "2013-01-03", "2013-01-04", downloader=downloader)
            return
        report = collect.collect(settings, "2013-01-03", "2013-01-04", downloader=downloader)
    entry = next(row for row in report["packages"] if row["package_id"] == "CREC-2013-01-04")
    assert entry["status"] == "no-issue"
    assert len(entry["evidence"]) == 2
    saved = store.read(settings.raw_dir("speeches", "govinfo", "CREC-2013-01-04"))
    assert saved == {"floor.xml": floor.encode()}


def test_later_rollcall_in_one_book_dates_all_books_in_the_same_sitting_conservatively():
    package = "CREC-2022-12-20"
    html = renditions(package)
    granule = package + "-pt3-PgS9325-2"
    html[granule] = html[granule].replace("</pre>", "[Rollcall Vote No. 2 Leg.]\n</pre>")
    assert parse.conservative_dates(
        metadata(package), package, html, vote_dates={(117, 2, 2): "2022-12-21"}
    ) == {"pt1": "2022-12-21", "pt2": "2022-12-21", "pt3": "2022-12-21"}


def test_empty_official_votes_cannot_silently_disable_the_overnight_check(settings):
    collected(settings)
    pd.DataFrame(columns=["congress", "session", "roll_number", "vote_date"]).to_parquet(
        settings.processed_dir("votes") / "rollcalls.parquet"
    )
    with pytest.raises(CheckFailed, match="rollcalls table is empty"):
        build.build(settings)


@pytest.mark.parametrize(
    ("classified", "narrative"),
    [
        (False, "  The Senate, at 11:25 p.m., adjourned sine die.\n"),
        (True, "       The Senate, at 11:25 p.m., adjourned sine die.\n"),
        (True, "  Mr. McCONNELL. Last year the Senate, at 11:25 p.m., adjourned sine die.\n"),
        (
            True,
            "  The Senate, at 11:25 p.m., adjourned sine die.\n"
            "  The Senate, at 11:30 p.m., adjourned until tomorrow.\n",
        ),
    ],
)
def test_quoted_or_nonterminal_sine_die_lines_do_not_prove_no_later_sitting(
    settings, classified, narrative
):
    name = "html/CREC-2013-01-03-pt1-PgS9-2.htm"
    html = (FIXTURE / Path(name).name).read_text().replace("</pre>", narrative + "</pre>")
    changes = {name: html.encode()}
    if classified:
        changes["mods.xml"] = adjournment_mods()
    install_lookups(settings)
    floor = (
        "<floor_activity><date_iso_8601>2013-01-04</date_iso_8601>"
        "<convsched>The Senate is scheduled to reconvene January 5, 2013.</convsched>"
        "</floor_activity>"
    )
    downloader, _ = mock_source(
        settings,
        {PACKAGE: issue_zip(changes=changes)},
        archive_days=["2013-01-03", "2013-01-04"],
        floor_xml=floor,
    )
    with downloader, pytest.raises(DownloadError, match="Incomplete"):
        collect.collect(settings, "2013-01-03", "2013-01-04", downloader=downloader)
    marker = settings.raw_dir("speeches", "govinfo", "CREC-2013-01-04") / "issue.json"
    assert not marker.exists()


def test_cached_issue_summary_refreshes_after_parser_change_without_content_download(settings):
    collected(settings)
    folder = settings.raw_dir("speeches", "govinfo", PACKAGE)
    before = {
        path.relative_to(folder): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file() and path.name != "issue.json"
    }
    marker = folder / "issue.json"
    old = json.loads(marker.read_text())
    old.pop("parser_version", None)
    old["speech_turns"] = -1
    old["coverage_dates"] = ["1900-01-01"]
    marker.write_text(json.dumps(old))
    downloader, calls = mock_source(settings)
    with downloader:
        collect.collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
    refreshed = json.loads(marker.read_text())
    assert refreshed["parser_version"] == collect.PARSER_VERSION
    assert refreshed["speech_turns"] == 6
    assert refreshed["coverage_dates"] == ["2013-01-03"]
    assert all("sitemap" in url or url == collect.ARCHIVE_URL for url in calls)
    assert {name: (folder / name).read_bytes() for name in before} == before


def test_real_december_21_margin_keeps_named_senators_and_excludes_officers():
    package = "CREC-2022-12-21"
    xml = (FIXTURE / f"{package}.mods-excerpt.xml").read_text()
    (article,) = parse.metadata_articles(xml, package)
    html = (FIXTURE / f"{package}-pt1-PgS9718-2.htm").read_text()
    assert "\n     \n" in html  # Retain the original padded blank lines.
    attributed, unresolved = parse_speeches(html, article)
    assert not unresolved
    assert [row["bioguide_id"] for row in attributed] == ["S000148", "M000639"]
    assert attributed[0]["speech"].startswith("Mr. President, before the HELP staff leaves")
    assert attributed[1]["speech"] == (
        "Mr. President, I ask unanimous consent that the order for the quorum call be rescinded."
    )
    assert all("The PRESIDENT pro tempore" not in row["speech"] for row in attributed)


def test_indented_quoted_speaker_without_a_body_margin_stays_inside_the_real_turn():
    article = Article(
        "2016-11-16",
        "CREC-2016-11-16-pt1-PgS1",
        "Test",
        "",
        "url",
        (Member("Mr. THUNE", "John Thune", "T000250", "SD", "R"),),
    )
    html = (
        "<pre>[Congressional Record Volume 163]\n[Senate]\n"
        "From the Congressional Record Online through the Government Publishing Office\n\n"
        "  Mr. THUNE. I quote a document:\n\n"
        "       Mr. MYSTERY. The quoted line.\n     Continued quoted material.\n</pre>"
    )
    attributed, unresolved = parse_speeches(html, article)
    assert len(attributed) == 1 and not unresolved
    assert "Mr. MYSTERY. The quoted line." in attributed[0]["speech"]


@pytest.mark.parametrize(
    ("category", "indent", "earlier_day"),
    [
        ("ALLOTHER", "  ", "2013-01-03"),
        ("SADDITIONAL", "  ", "2013-01-04"),
        ("ALLOTHER", "       ", "2013-01-04"),
    ],
)
def test_only_live_nonoverlapping_tallies_can_prove_an_earlier_article_date(
    category, indent, earlier_day
):
    xml = (FIXTURE / "mods-excerpt.xml").read_text()
    html = {path.stem: path.read_text() for path in FIXTURE.glob("CREC-2013-01-03-*.htm")}
    opening = "CREC-2013-01-03-pt1-PgS1"
    html[opening] = html[opening].replace("</pre>", "  The Senate met at noon.\n</pre>")
    later = "CREC-2013-01-03-pt1-PgS9-2"
    root = ET.fromstring(xml)
    ns = {"m": "http://www.loc.gov/mods/v3"}
    for item in root.findall("m:relatedItem[@type='constituent']", ns):
        if item.findtext("m:extension/m:accessId", namespaces=ns) == later:
            item.find("m:extension/m:subGranuleClass", ns).text = category
    xml = ET.tostring(root, encoding="unicode")
    html[later] = html[later].replace(
        "</pre>",
        indent + "The result was announced--yeas 60, nays 40, as follows:\n"
        "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n"
        "  The Senate (at 2:05 a.m.) adjourned until tomorrow.\n</pre>",
    )
    articles = parse.source_articles(xml, PACKAGE, html, vote_dates={(113, 1, 2): "2013-01-03"})
    days = {article.granule_id: article.date for article in articles}
    assert days["CREC-2013-01-03-pt1-PgS6-3"] == earlier_day
    # Sharing the vote's printed pages cannot prove that the whole article came first.
    assert days[later] == "2013-01-04"


def test_real_repeated_consent_introductions_have_proven_insertion_boundaries():
    package = "CREC-2022-12-15"
    xml = (FIXTURE / f"{package}.mods-excerpt.xml").read_text()
    rows = []
    for article in parse.metadata_articles(xml, package):
        html = (FIXTURE / f"{article.granule_id}.htm").read_text()
        attributed, unresolved = parse_speeches(html, article)
        assert not unresolved and len(attributed) == 1
        assert attributed[0]["_insertion_request"] is True
        assert "Transmittal No." not in attributed[0]["speech"]
        rows.extend(attributed)
    assert len(rows[0]["speech"]) > 500
    assert rows[0]["speech"] == rows[1]["speech"]
    assert rows[0]["bioguide_id"] == rows[1]["bioguide_id"] == "M000639"


@pytest.mark.parametrize("with_insertion", [True, False])
@pytest.mark.parametrize("same_title", [True, False])
def test_only_proven_repeated_document_introductions_are_collapsed(
    settings, with_insertion, same_title
):
    introduction = (
        "We have received formal notifications. " * 20
        + "I ask unanimous consent to have printed in the Record the following letters."
    )
    changes = {}
    for suffix, document in [
        ("PgS6-3", "Letter from sender one."),
        ("PgS9-2", "Letter from sender two."),
    ]:
        body = "  Mr. McCONNELL. " + introduction + "\n"
        if with_insertion:
            body += (
                "  There being no objection, the material was ordered to be printed in the\n"
                "Record, as follows:\n       " + document + "\n"
            )
        changes[f"html/CREC-2013-01-03-pt1-{suffix}.htm"] = transcript(body).encode()
    root = ET.fromstring((FIXTURE / "mods-excerpt.xml").read_text())
    ns = {"m": "http://www.loc.gov/mods/v3"}
    for item in root.findall("m:relatedItem[@type='constituent']", ns):
        if item.findtext("m:extension/m:accessId", namespaces=ns).endswith(("PgS6-3", "PgS9-2")):
            item.find("m:titleInfo/m:title", ns).text = (
                "ARMS SALES NOTIFICATION"
                if same_title
                or item.findtext("m:extension/m:accessId", namespaces=ns).endswith("PgS9-2")
                else "MORNING BUSINESS"
            )
    changes["mods.xml"] = ET.tostring(root, encoding="utf-8")
    collected(settings, {PACKAGE: issue_zip(changes=changes)})
    if not with_insertion:
        with pytest.raises(CheckFailed, match="Duplicate long speech"):
            build.build(settings)
        return
    table = pq.read_table(build.build(settings))
    assert table.num_rows == 1
    assert table.column("text").to_pylist() == [introduction]
    assert table.column("speech_id").to_pylist() == [PACKAGE + ":CREC-2013-01-03-pt1-PgS6-3:1"]


def test_authored_amendment_documents_without_floor_turns_do_not_fail_other_speeches(
    settings, caplog
):
    package = "CREC-2013-01-04"
    root = ET.fromstring(
        (FIXTURE / "mods-excerpt.xml").read_text().replace("2013-01-03", "2013-01-04")
    )
    ns = {"m": "http://www.loc.gov/mods/v3"}
    for item in root.findall("m:relatedItem[@type='constituent']", ns):
        if item.find("m:extension/m:congMember", ns) is not None:
            item.find("m:extension/m:subGranuleClass", ns).text = "SAMENDMENTTEXTIND"
    changes = {"mods.xml": ET.tostring(root, encoding="utf-8")}
    for suffix in ["PgS6-3", "PgS9-2"]:
        changes[f"html/{package}-pt1-{suffix}.htm"] = transcript(
            "AMENDMENTS SUBMITTED AND PROPOSED\n"
            "Section 1. This amendment modifies the proposed bill.\n"
        ).encode()
    collected(
        settings,
        {PACKAGE: issue_zip(), package: issue_zip(package, changes=changes)},
        end="2013-01-04",
    )
    table = pq.read_table(build.build(settings))
    assert table.num_rows == 6
    assert set(table.column("speech_date").to_pylist()) == {"2013-01-03"}
    assert package in caplog.text and "ZERO turns" in caplog.text


def human_date_archive_source(settings, floor):
    """Synthetic prior sitting plus the real historical missing-issue XML shape."""
    prior = "CREC-2014-12-16"
    name = f"html/{prior}-pt1-PgS9-2.htm"
    html = (
        (FIXTURE / "CREC-2013-01-03-pt1-PgS9-2.htm").read_text().replace("2013-01-03", "2014-12-16")
    )
    html = html.replace(
        "</pre>",
        "  There being no objection, the Senate, at 11:25 p.m., adjourned sine\ndie.\n</pre>",
    )
    mods = adjournment_mods().replace(b"2013-01-03", b"2014-12-16")
    install_lookups(settings)
    return mock_source(
        settings,
        {prior: issue_zip(prior, changes={name: html.encode(), "mods.xml": mods})},
        archive_days=["2014-12-16", "2014-12-24"],
        floor_xml=floor,
    )


@pytest.mark.parametrize(
    ("human", "iso", "extra", "accepted"),
    [
        ("Wednesday, December 24, 2014", None, "", True),
        ("Wednesday, December 24, 2014", "2014-12-24", "", True),
        ("Tuesday, December 24, 2014", None, "", False),
        ("Thursday, December 25, 2014", None, "", False),
        ("Wednesday, December 24, 2014", "2014-12-25", "", False),
        ("Wednesday, December 24, 2014", None, "<actions>A proceeding</actions>", False),
    ],
)
def test_actual_human_date_floor_xml_requires_consistent_dates_and_no_actions(
    settings, human, iso, extra, accepted
):
    floor = (
        (FIXTURE / "2014-12-24-floor.xml")
        .read_text()
        .replace("Wednesday, December 24, 2014", human)
    )
    if iso is not None:
        extra += f"<date_iso_8601>{iso}</date_iso_8601>"
    floor = floor.replace(
        "</daily_senate_floor_activity>", extra + "</daily_senate_floor_activity>"
    )
    downloader, _ = human_date_archive_source(settings, floor)
    with downloader:
        if not accepted:
            with pytest.raises(DownloadError, match="Incomplete"):
                collect.collect(settings, "2014-12-16", "2014-12-24", downloader=downloader)
            assert not (
                settings.raw_dir("speeches", "govinfo", "CREC-2014-12-24") / "issue.json"
            ).exists()
            return
        report = collect.collect(settings, "2014-12-16", "2014-12-24", downloader=downloader)
    issue = next(entry for entry in report["packages"] if entry["package_id"] == "CREC-2014-12-24")
    assert issue["status"] == "no-issue"
    saved = store.read(settings.raw_dir("speeches", "govinfo", "CREC-2014-12-24"))
    assert saved == {"floor.xml": floor.encode()}


def test_missing_issue_proof_reuses_cached_historical_floor_xml(settings):
    floor = (FIXTURE / "2014-12-24-floor.xml").read_text()
    downloader, calls = human_date_archive_source(settings, floor)
    with downloader:
        collect.collect(settings, "2014-12-16", "2014-12-24", downloader=downloader)
        marker = settings.raw_dir("speeches", "govinfo", "CREC-2014-12-24") / "issue.json"
        marker.unlink()  # Rebuild the classification from saved evidence.
        collect.collect(settings, "2014-12-16", "2014-12-24", downloader=downloader)
    assert len([url for url in calls if url.endswith("_Senate_Floor.xml")]) == 1
    assert json.loads(marker.read_text())["status"] == "no-issue"


def test_invalid_cached_floor_xml_is_a_clean_download_failure(settings):
    floor = (FIXTURE / "2014-12-24-floor.xml").read_text()
    downloader, calls = human_date_archive_source(settings, floor)
    with downloader:
        collect.collect(settings, "2014-12-16", "2014-12-24", downloader=downloader)
        marker = settings.raw_dir("speeches", "govinfo", "CREC-2014-12-24") / "issue.json"
        marker.unlink()
        cached = settings.raw_dir("speeches", "govinfo-index") / "2014-12-24-floor.xml"
        cached.write_text("<html>A cached error page</html>")
        with pytest.raises(DownloadError, match="rejected|Incomplete|floor"):
            collect.collect(settings, "2014-12-16", "2014-12-24", downloader=downloader)
    assert len([url for url in calls if url.endswith("_Senate_Floor.xml")]) == 1
    assert not marker.exists()


def test_narrow_year_top_up_keeps_older_sources_and_list_files(settings):
    second = "CREC-2014-01-03"
    collected(
        settings,
        {PACKAGE: issue_zip(), second: issue_zip(second)},
        end="2014-01-03",
    )
    assert pq.read_table(build.build(settings)).num_rows == 12
    index = settings.raw_dir("speeches", "govinfo-index")
    assert (index / "CREC_2013_sitemap.xml").exists()
    added = "CREC-2014-02-03"
    downloader, calls = mock_source(
        settings, {PACKAGE: issue_zip(), second: issue_zip(second), added: issue_zip(added)}
    )
    with downloader:
        collect.collect(settings, "2014-02-03", "2014-02-03", downloader=downloader)
    assert not any("CREC_2013_sitemap.xml" in url for url in calls)
    assert [url for url in calls if url.endswith(".zip")] == [
        f"https://www.govinfo.gov/content/pkg/{added}.zip"
    ]
    assert (index / "CREC_2013_sitemap.xml").exists()
    assert pq.read_table(build.build(settings)).num_rows == 18


def test_missing_saved_source_fails_the_build(settings):
    collected(settings)
    (settings.raw_dir("speeches", "govinfo", PACKAGE) / store.BUNDLE).unlink()
    with pytest.raises(CheckFailed, match="Source missing"):
        build.build(settings)
    assert not (settings.processed_dir("speeches") / "speeches.parquet").exists()


def test_collect_requires_official_rollcalls(settings):
    downloader, calls = mock_source(settings)
    with downloader, pytest.raises(DownloadError, match="roll-call dates are missing"):
        collect.collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
    assert not calls


@pytest.mark.parametrize("uncovered_vote_day", [False, True])
def test_refused_senate_floor_list_falls_back_to_rollcall_days(settings, uncovered_vote_day):
    install_lookups(settings)
    vote_days = ["2013-01-03"] + (["2013-01-05"] if uncovered_vote_day else [])
    pd.DataFrame(
        {
            "congress": [113] * len(vote_days),
            "session": [1] * len(vote_days),
            "roll_number": list(range(1, len(vote_days) + 1)),
            "vote_date": vote_days,
        }
    ).to_parquet(settings.processed_dir("votes") / "rollcalls.parquet")
    other = "CREC-2013-01-04"  # an issue on a day without votes
    downloader, calls = mock_source(
        settings, {PACKAGE: issue_zip(), other: issue_zip(other)}, archive_status=403
    )
    with downloader:
        if uncovered_vote_day:
            # A vote day with no issue of its own, and not printed in an earlier
            # one, is still caught.
            with pytest.raises(DownloadError, match="Incomplete"):
                collect.collect(settings, "2013-01-03", "2013-01-05", downloader=downloader)
            return
        report = collect.collect(settings, "2013-01-03", "2013-01-05", downloader=downloader)
    assert collect.ARCHIVE_URL in calls
    assert report["floor_days_source"] == "roll-call vote days"
    assert report["complete"]
    # Only issues on days without votes get the metadata check before their ZIP.
    assert any(url.endswith(f"/{other}/mods.xml") for url in calls)
    assert not any(url.endswith(f"/{PACKAGE}/mods.xml") for url in calls)


def test_saved_members_are_deterministic_and_never_silently_replaced(tmp_path):
    folder = tmp_path / "CREC-2013-01-03"
    entry = {"url": "https://www.govinfo.gov/metadata/pkg/x/mods.xml", "retrieved_at": RETRIEVED}
    store.save(folder, {"mods.xml": b"<mods/>"}, {"mods.xml": entry})
    first = (folder / store.BUNDLE).read_bytes()
    store.save(folder, {"mods.xml": b"<mods/>"}, {"mods.xml": entry})
    assert (folder / store.BUNDLE).read_bytes() == first
    assert len((folder / "manifest.jsonl").read_text().splitlines()) == 1
    with pytest.raises(store.StoreError, match="changed"):
        store.save(folder, {"mods.xml": b"<mods>different</mods>"}, {"mods.xml": entry})
    assert store.read(folder) == {"mods.xml": b"<mods/>"}


@pytest.mark.parametrize(
    "case",
    json.loads((FIXTURE / "insertion-formulas.json").read_text()),
    ids=lambda case: case["granule_id"],
)
def test_real_insertion_formula_variants_stop_before_the_document(case):
    article = Article(
        "2016-11-16",
        "CREC-2016-11-16-pt1-PgS1",
        "Test",
        "",
        "url",
        (Member("Mr. THUNE", "John Thune", "T000250", "SD", "R"),),
    )
    request = "I ask unanimous consent to include in the Record the following statement."
    rows, _ = parse_speeches(
        transcript(
            "  Mr. THUNE. " + request + "\n  " + case["formula"] + "\n\n"
            "       INSERTED DOCUMENT\n     Content belonging to the inserted document.\n"
            "  Mr. THUNE. My later remarks.\n"
        ),
        article,
    )
    assert [row["speech"] for row in rows] == [request, "My later remarks."]
    assert rows[0]["_insertion_request"] is True
    assert [row["turn_index"] for row in rows] == [1, 2]


def test_real_attached_documentation_request_keeps_hatch_introduction_only():
    granule = "CREC-2016-06-22-pt1-PgS4475-3"
    xml = (FIXTURE / f"{granule}.mods-excerpt.xml").read_text()
    (article,) = parse.metadata_articles(xml, "CREC-2016-06-22")
    rows, unresolved = parse_speeches((FIXTURE / f"{granule}.htm").read_text(), article)
    assert not unresolved and len(rows) == 1
    assert rows[0]["bioguide_id"] == "H000338"
    assert rows[0]["speech"] == (
        "Mr. President, I ask unanimous consent that the attached documentation "
        "from the Office of Compliance be printed in the Record."
    )
    assert rows[0]["_insertion_request"] is True
    assert rows[0]["turn_index"] == 1


@pytest.mark.parametrize(
    ("granule", "senator"),
    [
        ("CREC-2014-06-23-pt1-PgS3892-2", "T000250"),
        ("CREC-2020-11-12-pt1-PgS6664-3", "S000148"),
    ],
)
def test_real_absence_notices_require_live_tally_context(granule, senator):
    package = granule[:15]
    xml = (FIXTURE / f"{granule}.mods-excerpt.xml").read_text()
    (article,) = parse.metadata_articles(xml, package)
    html = (FIXTURE / f"{granule}.htm").read_text()
    rows, _ = parse_speeches(html, article)
    notice = next(row["speech"] for row in rows if row["bioguide_id"] == senator)
    assert len(notice) > 500
    assert parse.is_vote_announcement(notice, article.category, record_text(html))


def absence_notice():
    return (
        "The following Senators are necessarily absent: the Senator from Texas (Mr. Cruz), "
        "the Senator from Ohio (Mr. Portman), and the Senator from Idaho (Mr. Risch)."
    )


@pytest.mark.parametrize(
    ("category", "text", "source", "expected"),
    [
        (
            "SCLOTURE",
            absence_notice(),
            "  The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n",
            True,
        ),
        (
            "SEXECCAL",
            absence_notice(),
            "  The yeas and nays resulted--yeas 60, nays 40, as follows:\n"
            "[[Page S1]]\n\n[Rollcall Vote No. 2 Leg.]\nYEAS--60\n",
            True,
        ),
        (
            "SEXECSESSION",
            absence_notice(),
            "  The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\nNAYS--40\n",
            True,
        ),
        (
            "SADDITIONAL",
            absence_notice(),
            "  The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n",
            False,
        ),
        (
            "SCLOTURE",
            absence_notice(),
            "       The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n",
            False,
        ),
        ("SCLOTURE", absence_notice(), "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n", False),
        (
            "SCLOTURE",
            absence_notice(),
            "  The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\n",
            False,
        ),
        (
            "SCLOTURE",
            absence_notice(),
            "  The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\nAn intervening speech.\nYEAS--60\n",
            False,
        ),
        (
            "SCLOTURE",
            absence_notice() + "\n\nThis policy deserves our support.",
            "  The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n",
            False,
        ),
        (
            # Several absence lists with "Further, if present and voting:" lines.
            "SCLOTURE",
            absence_notice()
            + "\n\nFurther, if present and voting: the Senator from Texas (Mr. Cruz) would "
            "have voted ``nay'', and the Senator from Ohio (Mr. Portman) would have voted "
            "``nay.''\n\n" + absence_notice(),
            "  The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n",
            True,
        ),
        (
            "SCLOTURE",
            absence_notice() + "\n\n" + absence_notice() + "\n\nThis policy deserves our support.",
            "  The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n",
            False,
        ),
        (
            "SCLOTURE",
            '"' + absence_notice() + '"',
            "  The result was announced--yeas 60, nays 40, as follows:\n"
            "[Rollcall Vote No. 2 Leg.]\nYEAS--60\n",
            False,
        ),
    ],
)
def test_vote_announcement_classification_is_limited_to_pure_procedural_notices(
    category, text, source, expected
):
    assert parse.is_vote_announcement(text, category, source) is expected


def test_renumbered_identical_book_signature_preserves_every_source_field():
    xml = (FIXTURE / "mods-excerpt.xml").read_text()
    html = {path.stem: path.read_text() for path in FIXTURE.glob("CREC-2013-01-03-*.htm")}
    alias_xml = xml.replace("-pt1-", "-pt2-")
    alias_html = {
        granule.replace("-pt1-", "-pt2-"): text.replace(
            "[Congressional Record Volume 159, Number 1",
            "[Congressional Record Volume 159, Number 42",
        )
        for granule, text in html.items()
    }
    original = parse.book_signature(xml, PACKAGE, "pt1", html)
    assert original == parse.book_signature(alias_xml, "CREC-2013-01-03-i42", "pt2", alias_html)
    # A generated header reproduced later inside a quotation remains source content.
    key = "CREC-2013-01-03-pt1-PgS9-2"
    changed = dict(html)
    changed[key] = changed[key].replace(
        "</pre>", "[Congressional Record Volume 159, Number 42]\n</pre>"
    )
    assert parse.book_signature(xml, PACKAGE, "pt1", changed) != original


@pytest.mark.parametrize("change", ["body", "speaker", "title", "category", "subset", "date"])
def test_book_signature_rejects_books_that_only_partly_agree(change):
    xml = (FIXTURE / "mods-excerpt.xml").read_text()
    html = {path.stem: path.read_text() for path in FIXTURE.glob("CREC-2013-01-03-*.htm")}
    dates = {granule: "2013-01-03" for granule in html}
    original = parse.book_signature(xml, PACKAGE, "pt1", html, dates_by_granule=dates)
    if change == "body":
        key = "CREC-2013-01-03-pt1-PgS9-2"
        html[key] = html[key].replace("welcome everybody", "welcome everyone")
    elif change == "speaker":
        xml = xml.replace('bioGuideId="R000146"', 'bioGuideId="X000001"')
    elif change == "title":
        xml = xml.replace("OPENING OF THE 113TH CONGRESS", "A DIFFERENT SECTION TITLE")
    elif change == "category":
        xml = xml.replace("<subGranuleClass>ALLOTHER", "<subGranuleClass>SCLOTURE", 1)
    elif change == "subset":
        root = ET.fromstring(xml)
        ns = {"m": "http://www.loc.gov/mods/v3"}
        for item in root.findall("m:relatedItem[@type='constituent']", ns):
            if item.findtext("m:extension/m:accessId", namespaces=ns).endswith("PgS9-2"):
                root.remove(item)
        xml = ET.tostring(root, encoding="unicode")
    else:
        dates = {granule: "2013-01-04" for granule in html}
    assert parse.book_signature(xml, PACKAGE, "pt1", html, dates_by_granule=dates) != original


def test_full_build_parses_a_renumbered_identical_book_once(settings):
    generic = "CREC-2013-01-03"
    changes = {"mods.xml": (FIXTURE / "mods-excerpt.xml").read_bytes().replace(b"-pt1-", b"-pt2-")}
    changes.update(
        {
            "html/" + path.name.replace("-pt1-", "-pt2-"): path.read_bytes()
            for path in FIXTURE.glob("CREC-2013-01-03-*.htm")
        }
    )
    collected(settings, {generic: issue_zip(generic), PACKAGE: issue_zip(changes=changes)})
    table = pq.read_table(build.build(settings))
    assert table.num_rows == 6
    assert all(value.startswith(generic + ":") for value in table.column("speech_id").to_pylist())


@pytest.mark.parametrize("both_live_tallies", [True, False])
@pytest.mark.parametrize("includes_substantive_speech", [True, False])
def test_build_collapses_only_proven_repeated_absence_notices_preserving_debate(
    settings, both_live_tallies, includes_substantive_speech
):
    granule = "CREC-2014-06-23-pt1-PgS3892-2"
    (article,) = parse.metadata_articles(
        (FIXTURE / f"{granule}.mods-excerpt.xml").read_text(), "CREC-2014-06-23"
    )
    rows, _ = parse_speeches((FIXTURE / f"{granule}.htm").read_text(), article)
    notice = next(row["speech"] for row in rows if row["bioguide_id"] == "T000250")
    if includes_substantive_speech:
        notice += "\n\nThis nomination advances an important change in public policy."
    changes = {}
    for suffix, roll in [("PgS6-3", 2), ("PgS9-2", 3)]:
        debate = (
            "  Mr. REID. These are substantive remarks that must remain.\n" if roll == 2 else ""
        )
        indent = "  " if both_live_tallies or roll == 2 else "       "
        body = debate + "  Mr. McCONNELL. " + notice.replace("\n\n", "\n  ") + "\n"
        body += (
            "  The PRESIDING OFFICER. Are there further votes?\n"
            + indent
            + "The yeas and nays resulted--yeas 60, nays 40, as follows:\n"
            + f"[Rollcall Vote No. {roll} Leg.]\nYEAS--60\n"
        )
        changes[f"html/CREC-2013-01-03-pt1-{suffix}.htm"] = transcript(body).encode()
    root = ET.fromstring((FIXTURE / "mods-excerpt.xml").read_text())
    ns = {"m": "http://www.loc.gov/mods/v3"}
    for item in root.findall("m:relatedItem[@type='constituent']", ns):
        gid = item.findtext("m:extension/m:accessId", namespaces=ns)
        if gid.endswith(("PgS6-3", "PgS9-2")):
            item.find("m:extension/m:subGranuleClass", ns).text = (
                "SCLOTURE" if gid.endswith("PgS6-3") else "SEXECCAL"
            )
    changes["mods.xml"] = ET.tostring(root, encoding="utf-8")
    install_lookups(settings)
    pd.DataFrame(
        {
            "congress": [113, 113],
            "session": [1, 1],
            "roll_number": [2, 3],
            "vote_date": ["2013-01-03", "2013-01-03"],
        }
    ).to_parquet(settings.processed_dir("votes") / "rollcalls.parquet")
    with mock_source(settings, {PACKAGE: issue_zip(changes=changes)})[0] as downloader:
        collect.collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
    if not both_live_tallies or includes_substantive_speech:
        with pytest.raises(CheckFailed, match="Duplicate long speech"):
            build.build(settings)
        return
    table = pq.read_table(build.build(settings))
    assert table.num_rows == 2
    assert set(table.column("text").to_pylist()) == {
        notice,
        "These are substantive remarks that must remain.",
    }
    assert PACKAGE + ":CREC-2013-01-03-pt1-PgS6-3:2" in table.column("speech_id").to_pylist()
