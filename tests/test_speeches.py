"""Offline regression tests: actual Record renditions and synthetic failure cases."""

import csv
import gzip
import hashlib
import io
import json
import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import httpx
import pandas as pd
import pyarrow.parquet as pq
import pytest

from synth_senate.common.checks import CheckFailed
from synth_senate.common.http import Downloader, DownloadError
from synth_senate.speeches.build import SCHEMA, build
from synth_senate.speeches.collect import ARCHIVE_URL, collect
from synth_senate.speeches.import_snapshot import import_snapshot
from synth_senate.speeches.parse import metadata_articles, table_row, zip_articles, zip_turns
from synth_senate.speeches.record import Article, Member, parse_speeches, record_text

FIXTURE = Path(__file__).parent / "fixtures" / "speeches"
PACKAGE = "CREC-2013-01-03-v159"
RETRIEVED = "2026-11-23T12:00:00Z"
CANONICAL = {"R000146", "M000355"}


def fixture_zip(reverse=False, metadata=None):
    files = [(f"{PACKAGE}/mods.xml", metadata or (FIXTURE / "mods-excerpt.xml").read_bytes())]
    files += [(f"{PACKAGE}/html/{p.name}", p.read_bytes()) for p in sorted(FIXTURE.glob("*.htm"))]
    files.append((f"{PACKAGE}/html/aggregate.htm", b"not an article"))
    target = io.BytesIO()
    with ZipFile(target, "w", ZIP_DEFLATED) as zipped:
        for name, data in reversed(files) if reverse else files:
            zipped.writestr(
                ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data, compress_type=ZIP_DEFLATED
            )
    return target.getvalue()


def manifest_file(folder, name, data, url="https://www.govinfo.gov/example"):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    with (folder / "manifest.jsonl").open("a") as stream:
        stream.write(
            json.dumps(
                {
                    "file": name,
                    "url": url,
                    "status": 200,
                    "retrieved_at": RETRIEVED,
                    "bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                }
            )
            + "\n"
        )
    return path


def sources(settings, complete=True):
    senators = settings.processed_dir("senators")
    senators.mkdir(parents=True)
    pd.DataFrame({"bioguide_id": sorted(CANONICAL)}).to_parquet(senators / "senators.parquet")
    folder = settings.raw_dir("speeches", "govinfo-zip")
    path = manifest_file(folder, f"{PACKAGE}.zip", fixture_zip())
    (folder / "collection.json").write_text(
        json.dumps(
            {
                "start": "2013-01-03",
                "end": "2026-11-23",
                "complete": complete,
                "discovery_complete": True,
                "packages": [{"package_id": PACKAGE, "status": "ok", "senate_articles": 3}],
            }
        )
    )
    return path


def test_real_zip_selects_only_senate_and_has_deterministic_turns():
    with ZipFile(io.BytesIO(fixture_zip())) as zipped:
        assert len(zip_articles(zipped, PACKAGE)) == 3
        rows = list(zip_turns(zipped, PACKAGE))
    with ZipFile(io.BytesIO(fixture_zip(reverse=True))) as zipped:
        assert list(zip_turns(zipped, PACKAGE)) == rows
    assert len(rows) == 6
    assert rows[0]["bioguide_id"] == "R000146"
    assert rows[-1]["bioguide_id"] == "M000355"
    assert "welcome everybody back" in rows[-1]["speech"]


def test_canonical_identity_changes_do_not_change_speech_ids():
    with ZipFile(io.BytesIO(fixture_zip())) as zipped:
        row = next(zip_turns(zipped, PACKAGE))
    known = table_row(row, CANONICAL, RETRIEVED)
    unknown = table_row(row, set(), RETRIEVED)
    assert known["speech_id"] == unknown["speech_id"]
    assert unknown["bioguide_id"] is None
    assert known["mentioned_measure_ids"] is None


def transcript(body):
    return f"<pre>[Congressional Record Volume 162]\n[Senate]\n{body}</pre>"


def test_unknown_speaker_roles_and_quotes_are_boundaries():
    members = (Member("Mr. THUNE", "John Thune", "T000250", "SD", "R"),)
    article = Article("2016-11-16", "CREC-2016-11-16-pt1-PgS1", "Test", "", "url", members)
    html = transcript(
        "  Mr. THUNE. Known.\n       Mr. MYSTERY. Quoted.\n"
        "  Mrs. Manager DEMINGS. A House manager.\n"
        "  Mr. MYSTERY. Unknown.\n  The PRESIDING OFFICER. Stop.\n"
    )
    rows, unresolved = parse_speeches(html, article)
    assert rows[0]["speech"] == "Known. Mr. MYSTERY. Quoted."
    assert unresolved[0]["speech"] == "Unknown."
    assert [r["turn_index"] for r in rows + unresolved] == [1, 2]


def test_ambiguous_surnames_stay_unresolved():
    members = (
        Member("Mr. SCOTT of Florida", "Rick Scott", "S001217", "FL", "R"),
        Member("Mr. SCOTT of South Carolina", "Tim Scott", "S001184", "SC", "R"),
    )
    article = Article("2016-11-16", "CREC-2016-11-16-pt1-PgS1", "Test", "", "url", members)
    rows, unresolved = parse_speeches(
        transcript("  Mr. SCOTT of Florida. One.\n  Mr. SCOTT. Two.\n"), article
    )
    assert rows[0]["bioguide_id"] == "S001217"
    assert unresolved[0]["bioguide_id"] == ""


def test_branded_200_error_page_is_rejected():
    with pytest.raises(ValueError):
        record_text("<html>Page not found | GovInfo</html>")


def test_build_exact_schema_real_nulls_and_csv_roundtrip(settings):
    sources(settings)
    path = build(settings, csv_export=True)
    table = pq.read_table(path)
    assert table.schema.remove_metadata() == SCHEMA
    assert table.num_rows == 6
    assert table.column("mentioned_measure_ids").null_count == 6
    assert table.column("bioguide_id").null_count == 0
    with path.with_suffix(".csv").open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert list(rows[0]) == SCHEMA.names
    assert rows[-1]["text"] == table.to_pydict()["text"][-1]
    original = path.read_bytes()
    build(settings)
    assert path.read_bytes() == original


def test_unknown_canonical_ids_remain_null_in_the_table(settings):
    sources(settings)
    pd.DataFrame({"bioguide_id": ["M000355"]}).to_parquet(
        settings.processed_dir("senators") / "senators.parquet"
    )
    table = pq.read_table(build(settings))
    assert table.column("bioguide_id").null_count == 4
    assert table.num_rows == 6


def test_metadata_date_is_required_and_must_match_package():
    xml = (FIXTURE / "mods-excerpt.xml").read_text()
    assert metadata_articles(xml, PACKAGE)
    with pytest.raises(ValueError, match="date"):
        metadata_articles(re.sub(r"<dateIssued[^>]*>.*?</dateIssued>", "", xml), PACKAGE)
    with pytest.raises(ValueError, match="date"):
        metadata_articles(xml, "CREC-2013-01-04")


def test_printed_calendar_date_overrides_incorrect_metadata_without_changing_ids():
    xml = (
        (FIXTURE / "mods-excerpt.xml")
        .read_text()
        .replace("<granuleDate>2013-01-03</granuleDate>", "<granuleDate>2013-01-04</granuleDate>")
    )
    with ZipFile(io.BytesIO(fixture_zip(metadata=xml.encode()))) as zipped:
        shifted = list(zip_turns(zipped, PACKAGE))
    with ZipFile(io.BytesIO(fixture_zip())) as zipped:
        original = list(zip_turns(zipped, PACKAGE))
    assert {row["date"] for row in shifted} == {"2013-01-03"}
    for before, after in zip(original, shifted, strict=True):
        first = table_row(before, CANONICAL, RETRIEVED)
        second = table_row(after, CANONICAL, RETRIEVED)
        assert first["speech_id"] == second["speech_id"]
        assert second["speech_date"] == "2013-01-03"


def test_build_requires_canonical_table(settings):
    with pytest.raises(FileNotFoundError):
        build(settings)


def test_failed_validation_preserves_previous_output(settings):
    source = sources(settings)
    path = build(settings)
    before = path.read_bytes()
    source.write_bytes(b"corrupted")
    with pytest.raises(CheckFailed, match="checksum"):
        build(settings)
    assert path.read_bytes() == before


def test_incomplete_collection_requires_explicit_override(settings):
    sources(settings, complete=False)
    with pytest.raises(CheckFailed, match="incomplete"):
        build(settings)
    assert build(settings, allow_incomplete=True).exists()


@pytest.mark.parametrize("status", ["error", "unrecognized"])
def test_inconsistent_complete_report_never_writes_a_table(settings, status):
    sources(settings)
    path = settings.raw_dir("speeches", "govinfo-zip") / "collection.json"
    report = json.loads(path.read_text())
    report["packages"][0]["status"] = status
    path.write_text(json.dumps(report))
    with pytest.raises(CheckFailed, match="status|errors"):
        build(settings)
    assert not (settings.processed_dir("speeches") / "speeches.parquet").exists()


def test_future_content_fails_before_write(settings):
    source = sources(settings)
    manifest = source.parent / "manifest.jsonl"
    record = json.loads(manifest.read_text())
    record["retrieved_at"] = "2012-12-31T12:00:00Z"
    manifest.write_text(json.dumps(record) + "\n")
    with pytest.raises(CheckFailed, match="after retrieval"):
        build(settings)
    assert not (settings.processed_dir("speeches") / "speeches.parquet").exists()


def test_duplicate_keys_fail(settings):
    sources(settings)
    folder = settings.raw_dir("speeches", "govinfo-zip")
    report = json.loads((folder / "collection.json").read_text())
    report["packages"] *= 2
    (folder / "collection.json").write_text(json.dumps(report))
    with pytest.raises(CheckFailed, match="duplicate"):
        build(settings)


def test_collection_skips_cached_sources_and_uses_shared_manifest(settings):
    calls = []
    sitemap = (
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>https://www.govinfo.gov/app/details/{PACKAGE}</loc></url></urlset>"
    )

    def respond(request):
        calls.append(str(request.url))
        assert request.headers["user-agent"] == settings.user_agent
        if "sitemap" in request.url.path:
            return httpx.Response(200, text=sitemap)
        if str(request.url) == ARCHIVE_URL:
            return httpx.Response(200, text="CREC-2013-01-03/")
        if request.url.path.endswith("mods.xml"):
            return httpx.Response(200, content=(FIXTURE / "mods-excerpt.xml").read_bytes())
        return httpx.Response(200, content=fixture_zip())

    with Downloader(settings.user_agent, 0, transport=httpx.MockTransport(respond)) as downloader:
        report = collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
        assert report["complete"]
        assert len(calls) == 5
        collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
        assert len(calls) == 5
    folder = settings.raw_dir("speeches", "govinfo-zip")
    record = json.loads((folder / "manifest.jsonl").read_text())
    assert record["sha256"] == hashlib.sha256(fixture_zip()).hexdigest()


def test_collection_records_malformed_zip_as_failure(settings):
    sitemap = (
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>https://www.govinfo.gov/app/details/{PACKAGE}</loc></url></urlset>"
    )

    def respond(request):
        if "sitemap" in request.url.path:
            return httpx.Response(200, text=sitemap)
        if str(request.url) == ARCHIVE_URL:
            return httpx.Response(200, text="CREC-2013-01-03/")
        if request.url.path.endswith("mods.xml"):
            return httpx.Response(200, content=(FIXTURE / "mods-excerpt.xml").read_bytes())
        return httpx.Response(200, text="<html>Page not found</html>")

    with Downloader(settings.user_agent, 0, transport=httpx.MockTransport(respond)) as downloader:
        with pytest.raises(DownloadError, match="Incomplete"):
            collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
    folder = settings.raw_dir("speeches", "govinfo-zip")
    report = json.loads((folder / "collection.json").read_text())
    assert not report["complete"]
    assert report["packages"][0]["status"] == "error"
    assert (folder / f"{PACKAGE}.zip").exists()  # retained, never mistaken for usable data


def test_persistent_source_block_stops_collection(settings):
    sitemap = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        f"<url><loc>https://www.govinfo.gov/app/details/{PACKAGE}</loc></url></urlset>"
    )
    zip_requests = []

    def respond(request):
        if "sitemap" in request.url.path:
            return httpx.Response(200, text=sitemap)
        if str(request.url) == ARCHIVE_URL:
            return httpx.Response(200, text="CREC-2013-01-03/")
        if request.url.path.endswith("mods.xml"):
            return httpx.Response(200, content=(FIXTURE / "mods-excerpt.xml").read_bytes())
        zip_requests.append(str(request.url))
        return httpx.Response(403)

    with Downloader(
        settings.user_agent, 0, max_retries=0, transport=httpx.MockTransport(respond)
    ) as downloader:
        with pytest.raises(DownloadError, match="403"):
            collect(settings, "2013-01-03", "2013-01-03", downloader=downloader)
    report = json.loads(
        (settings.raw_dir("speeches", "govinfo-zip") / "collection.json").read_text()
    )
    assert not report["complete"]
    assert "403" in report["fatal_error"]
    assert len(zip_requests) == 1


def test_local_import_is_unchanged_idempotent_and_honest(settings, tmp_path):
    source = tmp_path / "legacy"
    source.mkdir()
    path = source / "snapshot.csv"
    path.write_text("date,speech\n2013-01-03,test\n")
    for suffix in [".unresolved.csv", ".coverage.csv", ".errors.csv"]:
        path.with_suffix(suffix).write_text("header\n")
    path.with_suffix(".manifest.json").write_text(
        json.dumps(
            {
                "created_at_utc": RETRIEVED,
                "limited_dates": None,
                "filters": {
                    "speaking_only": False,
                    "exclude_inserted": False,
                    "exclude_procedural": False,
                    "exclude_submitted": False,
                },
            }
        )
    )
    with gzip.open(path.with_suffix(".sources.jsonl.gz"), "wt") as stream:
        stream.write("{}\n")
    dest = import_snapshot(settings, path)
    original_manifest = (dest.parent / "manifest.jsonl").read_bytes()
    assert dest.read_bytes() == path.read_bytes()
    assert import_snapshot(settings, path) == dest
    assert (dest.parent / "manifest.jsonl").read_bytes() == original_manifest
    assert "not original GovInfo HTML" in original_manifest.decode()
    path.write_text("changed")
    with pytest.raises(ValueError, match="differs"):
        import_snapshot(settings, path)
