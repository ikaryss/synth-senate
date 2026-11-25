"""Offline checks for the explicitly requested speech-source cleanup."""

import gzip
import json
from pathlib import Path
from zipfile import ZipFile

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import synth_senate.speeches.cleanup as cleanup_module
from synth_senate import cli
from synth_senate.common.checks import CheckFailed
from synth_senate.common.tables import write_table
from synth_senate.speeches.build import SCHEMA
from synth_senate.speeches.cleanup import cleanup
from synth_senate.speeches.import_snapshot import checksum


def _record(path: Path) -> None:
    record = {
        "file": path.name,
        "url": "https://www.govinfo.gov/example",
        "retrieved_at": "2026-11-24T00:00:00Z",
        "sha256": checksum(path),
        "bytes": path.stat().st_size,
    }
    with (path.parent / "manifest.jsonl").open("a") as stream:
        stream.write(json.dumps(record) + "\n")


def _exports(settings, *, complete=True, measures=None):
    df = pd.DataFrame(
        [
            {
                "speech_id": "CREC-2013-01-03/section/1",
                "bioguide_id": "A000001",
                "speech_date": "2013-01-03",
                "title": 'Title, with "quotes"',
                "text": 'Text, with "quotes"\nand a second line.',
                "mentioned_measure_ids": measures,
            },
            {
                "speech_id": "CREC-2013-01-03/section/2",
                "bioguide_id": None,
                "speech_date": "2013-01-03",
                "title": None,
                "text": "A turn without an identified speaker.",
                "mentioned_measure_ids": None,
            },
        ]
    )
    processed = settings.processed_dir("speeches")
    parquet = processed / "speeches.parquet"
    csv_path = processed / "speeches.csv"
    write_table(df, SCHEMA, parquet)
    df.to_csv(csv_path, index=False)
    report = {
        "rows": 2,
        "parquet_sha256": checksum(parquet),
        "collection_complete": complete,
    }
    (processed / "build_report.json").write_text(json.dumps(report))
    raw = settings.raw_dir("speeches", "govinfo-zip").parent
    folder = raw / "govinfo-zip"
    folder.mkdir(parents=True)
    payload = folder / "source.zip"
    payload.write_bytes(b"downloaded source fixture")
    _record(payload)
    (folder / "collection.json").write_text(json.dumps({"complete": complete, "packages": []}))
    legacy = raw / "legacy-csv"
    legacy.mkdir()
    (legacy / "old.csv").write_text("legacy source payload\n")
    _record(legacy / "old.csv")
    for name in ("old.coverage.csv", "old.errors.csv", "old.manifest.json"):
        (legacy / name).write_text("{}\n")
        _record(legacy / name)
    with gzip.open(legacy / "old.sources.jsonl.gz", "wt") as stream:
        stream.write('{"url":"https://www.govinfo.gov/original"}\n')
    _record(legacy / "old.sources.jsonl.gz")
    return parquet, csv_path, raw


def test_cleanup_preserves_provenance_and_only_deletes_owned_raw(settings, tmp_path):
    parquet, csv_path, raw = _exports(settings)
    senators = settings.raw_dir("senators", "example")
    senators.mkdir(parents=True)
    untouched = senators / "original.json"
    untouched.write_text("other owner")
    external = tmp_path / "yesterdays.csv"
    external.write_text("original external snapshot")
    before = checksum(parquet), checksum(csv_path)
    report = cleanup(settings, parquet, csv_path)
    assert report["deleted_raw"]
    assert report["rows"] == 2
    assert report["collection_complete"]
    assert not raw.exists()
    assert untouched.read_text() == "other owner"
    assert external.read_text() == "original external snapshot"
    assert before == (checksum(parquet), checksum(csv_path))
    audit = parquet.parent / report["audit_directory"]
    assert (audit / "cleanup_plan.json").exists()
    assert (audit / "govinfo-zip" / "collection.json").exists()
    with gzip.open(audit / "govinfo-zip" / "manifest.jsonl.gz", "rt") as stream:
        assert json.loads(stream.readline())["file"] == "source.zip"
    assert (audit / "legacy-csv" / "old.sources.jsonl.gz").exists()
    assert not (audit / "legacy-csv" / "old.csv").exists()
    assert not (audit / "govinfo-zip" / "source.zip").exists()
    for entry in report["retained_provenance"]:
        assert checksum(audit / entry["file"]) == entry["sha256"]
    assert cleanup(settings, parquet, csv_path) == report


def test_cleanup_explicit_partial_build_remains_partial(settings):
    parquet, csv_path, raw = _exports(settings, complete=False)
    report = cleanup(settings, parquet, csv_path)
    assert report["collection_complete"] is False
    assert not raw.exists()


def test_cleanup_accepts_tracked_html_and_pdf_date_caches(settings):
    parquet, csv_path, raw = _exports(settings)
    for folder_name, file_name in (
        ("govinfo-dates", "opening.htm"),
        ("govinfo-dates", "opening.pdf"),
        ("date-audit", "prior-opening.htm"),
    ):
        folder = raw / folder_name
        folder.mkdir(exist_ok=True)
        path = folder / file_name
        path.write_text("unchanged date-verification source fixture")
        _record(path)
    report = cleanup(settings, parquet, csv_path)
    assert not raw.exists()
    audit = parquet.parent / report["audit_directory"]
    assert (audit / "govinfo-dates" / "manifest.jsonl.gz").exists()
    assert (audit / "date-audit" / "manifest.jsonl.gz").exists()
    assert not (audit / "govinfo-dates" / "opening.pdf").exists()


@pytest.mark.parametrize("measures", [[], ["118-s-1"], ["118-s-1", "118-hr-2"]])
def test_cleanup_compares_nullable_list_values(settings, measures):
    parquet, csv_path, _ = _exports(settings, measures=measures)
    assert cleanup(settings, parquet, csv_path)["rows"] == 2


@pytest.mark.parametrize("mutation", ["csv", "checksum", "untracked", "missing", "symlink"])
def test_validation_failure_does_not_delete_any_source(settings, mutation):
    parquet, csv_path, raw = _exports(settings)
    payload = raw / "govinfo-zip" / "source.zip"
    if mutation == "csv":
        csv_path.write_text(csv_path.read_text().replace("A turn without", "Changed turn without"))
    elif mutation == "checksum":
        payload.write_bytes(b"changed")
    elif mutation == "untracked":
        (raw / "govinfo-zip" / "surprise.txt").write_text("do not delete")
    elif mutation == "missing":
        payload.unlink()
    elif mutation == "symlink":
        payload.unlink()
        payload.symlink_to(csv_path)
    before = sorted(str(path.relative_to(raw)) for path in raw.rglob("*"))
    with pytest.raises(CheckFailed):
        cleanup(settings, parquet, csv_path)
    assert raw.exists()
    assert sorted(str(path.relative_to(raw)) for path in raw.rglob("*")) == before


def test_cleanup_refuses_schema_drift(settings):
    parquet, csv_path, raw = _exports(settings)
    pq.write_table(pa.table({"speech_id": ["x"]}), parquet)
    with pytest.raises(CheckFailed, match="schema"):
        cleanup(settings, parquet, csv_path)
    assert (raw / "govinfo-zip" / "source.zip").exists()


def test_cleanup_refuses_stale_build_report(settings):
    parquet, csv_path, raw = _exports(settings)
    report_path = parquet.parent / "build_report.json"
    report = json.loads(report_path.read_text())
    report["rows"] = 3
    report_path.write_text(json.dumps(report))
    with pytest.raises(CheckFailed, match="build report"):
        cleanup(settings, parquet, csv_path)
    assert (raw / "govinfo-zip" / "source.zip").exists()


def test_cleanup_refuses_changed_collection_report(settings):
    parquet, csv_path, raw = _exports(settings)
    path = raw / "govinfo-zip" / "collection.json"
    path.write_text(json.dumps({"complete": False}))
    with pytest.raises(CheckFailed, match="completeness changed"):
        cleanup(settings, parquet, csv_path)
    assert (raw / "govinfo-zip" / "source.zip").exists()


def test_cleanup_checks_manifest_snapshot_from_build(settings):
    parquet, csv_path, raw = _exports(settings)
    report_path = parquet.parent / "build_report.json"
    report = json.loads(report_path.read_text())
    report["raw_manifest_sha256"] = {"govinfo-zip/manifest.jsonl": "changed"}
    report_path.write_text(json.dumps(report))
    with pytest.raises(CheckFailed, match="manifest changed"):
        cleanup(settings, parquet, csv_path)
    assert (raw / "govinfo-zip" / "source.zip").exists()


def test_source_change_before_deletion_restores_raw_tree(settings, monkeypatch):
    parquet, csv_path, raw = _exports(settings)
    original_inventory = cleanup_module._inventory
    calls = 0

    def changed_during_validation(path):
        nonlocal calls
        calls += 1
        if calls == 2:
            (path / "govinfo-zip" / "source.zip").write_text("concurrent change")
        return original_inventory(path)

    monkeypatch.setattr(cleanup_module, "_inventory", changed_during_validation)
    with pytest.raises(CheckFailed, match="checksum"):
        cleanup(settings, parquet, csv_path)
    assert (raw / "govinfo-zip" / "source.zip").read_text() == "concurrent change"
    assert (raw / "legacy-csv" / "old.csv").exists()
    assert not (parquet.parent / "cleanup_report.json").exists()


def test_cleanup_refuses_unsafe_manifest_paths(settings):
    parquet, csv_path, raw = _exports(settings)
    manifest = raw / "govinfo-zip" / "manifest.jsonl"
    with manifest.open("a") as stream:
        stream.write(json.dumps({"file": "../../outside.csv"}) + "\n")
    with pytest.raises(CheckFailed, match="unsafe manifest"):
        cleanup(settings, parquet, csv_path)
    assert (raw / "govinfo-zip" / "source.zip").exists()


def test_cli_build_exports_and_cleans_up_real_fixture_sources(settings, monkeypatch):
    package = "CREC-2013-01-03-v159"
    fixture = Path(__file__).parent / "fixtures" / "speeches"
    raw = settings.raw_dir("speeches", "govinfo-zip")
    raw.mkdir(parents=True)
    source = raw / f"{package}.zip"
    with ZipFile(source, "w") as zipped:
        zipped.writestr(f"{package}/mods.xml", (fixture / "mods-excerpt.xml").read_bytes())
        for html in fixture.glob("*.htm"):
            zipped.writestr(f"{package}/html/{html.name}", html.read_bytes())
    _record(source)
    (raw / "collection.json").write_text(
        json.dumps(
            {
                "start": "2013-01-03",
                "end": "2013-01-03",
                "complete": True,
                "discovery_complete": True,
                "expected_packages": 1,
                "packages": [{"package_id": package, "status": "ok"}],
            }
        )
    )
    senators = settings.processed_dir("senators") / "senators.parquet"
    senators.parent.mkdir(parents=True)
    pd.DataFrame({"bioguide_id": ["R000146", "M000355"]}).to_parquet(senators)
    senator_hash = checksum(senators)
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    # --delete-raw implies a CSV export even without the separate --csv flag.
    assert cli.main(["build", "speeches", "--delete-raw"]) == 0
    processed = settings.processed_dir("speeches")
    table = pq.read_table(processed / "speeches.parquet")
    assert table.schema.names == SCHEMA.names
    assert table.num_rows == 6
    assert (processed / "speeches.csv").exists()
    assert checksum(senators) == senator_hash
    assert not raw.parent.exists()
    report = json.loads((processed / "cleanup_report.json").read_text())
    assert report["deleted_raw"] is True
    assert report["collection_complete"] is True
    assert report["rows"] == table.num_rows
