"""Remove owned speech downloads only after validating both processed exports.

The user opted out of raw retention for speeches. Compact provenance is retained
under processed/speeches/source_audit before any source payload is removed.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import shutil
import sys
import tempfile
from itertools import zip_longest
from pathlib import Path
from uuid import uuid4

import pyarrow.parquet as pq

from synth_senate.common.checks import CheckFailed
from synth_senate.common.config import Settings
from synth_senate.common.http import read_manifest, utc_now
from synth_senate.speeches.build import SCHEMA
from synth_senate.speeches.import_snapshot import checksum

SOURCES = {"govinfo-index", "govinfo-zip", "govinfo-dates", "date-audit", "legacy-csv"}


def _fail(message: str) -> None:
    raise CheckFailed(f"Speech cleanup refused: {message}")


def _plain_path(path: Path, root: Path) -> None:
    """Do not follow a symlink in the owned data tree."""
    try:
        relative = path.relative_to(root)
    except ValueError:
        _fail(f"path is outside the data directory: {path}")
    if ".." in relative.parts:
        _fail(f"parent traversal in path: {path}")
    current = root
    for part in (None, *relative.parts):
        if part is not None:
            current = current / part
        if current.is_symlink():
            _fail(f"symlink: {current}")


def _csv_cell_matches(value, cell: str) -> bool:
    if value is None:
        return cell == ""
    if isinstance(value, list):
        # The builder currently emits nulls. Accept the unambiguous Python/JSON
        # list forms too, so a future optional measure extraction remains usable.
        return cell in {json.dumps(value), str(value)}
    return cell == value


def _validate_outputs(parquet_path: Path, csv_path: Path) -> tuple[int, dict]:
    parquet = pq.ParquetFile(parquet_path)
    if not parquet.schema_arrow.equals(SCHEMA, check_metadata=False):
        _fail("Parquet schema differs from the six-column speeches contract")
    csv.field_size_limit(sys.maxsize)
    count = 0
    with csv_path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != SCHEMA.names:
            _fail("CSV columns differ from the six-column speeches contract")
        parquet_rows = (
            row for batch in parquet.iter_batches(batch_size=2048) for row in batch.to_pylist()
        )
        for count, (row, exported) in enumerate(zip_longest(parquet_rows, reader), 1):
            if row is None or exported is None:
                _fail("Parquet and CSV row counts differ")
            if None in exported or any(
                not _csv_cell_matches(row[column], exported[column]) for column in SCHEMA.names
            ):
                _fail(f"CSV differs from Parquet at data row {count}")
    if not count:
        _fail("processed exports are empty")
    return count, {
        "parquet_sha256": checksum(parquet_path),
        "csv_sha256": checksum(csv_path),
    }


def _inventory(raw: Path) -> list[dict]:
    """All source files must have an unchanged latest manifest entry."""
    inventory = []
    for folder in sorted(raw.iterdir()):
        if folder.is_symlink() or not folder.is_dir() or folder.name not in SOURCES:
            _fail(f"unexpected raw entry: {folder}")
        manifest = folder / "manifest.jsonl"
        if manifest.is_symlink():
            _fail(f"symlink: {manifest}")
        records = read_manifest(folder)
        for name in records:
            if Path(name).name != name or name in {".", "..", "manifest.jsonl"}:
                _fail(f"unsafe manifest file name: {name!r}")
        actual = {}
        for path in sorted(folder.iterdir()):
            if path.is_symlink() or not path.is_file():
                _fail(f"symlink, directory or special file: {path}")
            digest = checksum(path)
            size = path.stat().st_size
            special = path.name == "manifest.jsonl" or (
                folder.name == "govinfo-zip" and path.name == "collection.json"
            )
            if not special:
                record = records.get(path.name)
                if record is None:
                    _fail(f"untracked source file: {path}")
                if digest != record.get("sha256") or size != record.get("bytes"):
                    _fail(f"source checksum or byte count changed: {path}")
                actual[path.name] = True
            inventory.append({"file": str(path.relative_to(raw)), "bytes": size, "sha256": digest})
        missing = records.keys() - actual.keys()
        if missing:
            _fail(f"manifest source missing from {folder}: {sorted(missing)[:3]}")
    return inventory


def _preserve(path: Path) -> bool:
    return (
        path.name == "manifest.jsonl"
        or (path.parent.name == "govinfo-zip" and path.name == "collection.json")
        or (
            path.parent.name == "legacy-csv"
            and path.name.endswith(
                (".sources.jsonl.gz", ".manifest.json", ".coverage.csv", ".errors.csv")
            )
        )
    )


def _write_json(path: Path, payload: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def cleanup(settings: Settings, parquet_path: Path, csv_path: Path) -> dict:
    """Validate exports, retain provenance atomically, then remove raw/speeches.

    A deliberately partial build is allowed only when its build report explicitly
    records ``collection_complete: false``. Cleanup never claims full coverage.
    Validation errors leave all raw payloads untouched. Other parts and the
    original external CSV snapshot are outside the deletion boundary.
    """
    data_root = settings.data_dir.absolute()
    processed = settings.processed_dir("speeches").absolute()
    raw = settings.raw_dir("speeches", "govinfo-zip").parent.absolute()
    parquet_path, csv_path = Path(parquet_path).absolute(), Path(csv_path).absolute()
    try:
        for path in (processed, raw, parquet_path, csv_path):
            _plain_path(path, data_root)
        if parquet_path != processed / "speeches.parquet" or csv_path != processed / "speeches.csv":
            _fail("export paths must be processed/speeches/speeches.parquet and speeches.csv")
        rows, output_hashes = _validate_outputs(parquet_path, csv_path)
        report_path = processed / "build_report.json"
        _plain_path(report_path, data_root)
        build_report = json.loads(report_path.read_text())
        if build_report.get("rows") != rows or (
            build_report.get("parquet_sha256") != output_hashes["parquet_sha256"]
        ):
            _fail("build report does not match the validated Parquet export")
        if not isinstance(build_report.get("collection_complete"), bool):
            _fail("build report must explicitly identify complete or partial coverage")
        if not raw.exists():
            previous_path = processed / "cleanup_report.json"
            _plain_path(previous_path, data_root)
            previous = json.loads(previous_path.read_text())
            if not previous.get("deleted_raw") or any(
                previous.get(key) != value for key, value in output_hashes.items()
            ):
                _fail("raw data is absent without a matching completed cleanup report")
            return previous
        inventory = _inventory(raw)
        collection_path = raw / "govinfo-zip" / "collection.json"
        collection = json.loads(collection_path.read_text())
        if collection.get("complete") != build_report["collection_complete"]:
            _fail("collection completeness changed since the build")
        if build_report.get("collection_sha256") not in (None, checksum(collection_path)):
            _fail("collection report changed since the build")
        for relative, digest in build_report.get("raw_manifest_sha256", {}).items():
            path = raw / relative
            _plain_path(path, raw)
            if checksum(path) != digest:
                _fail(f"source manifest changed since the build: {relative}")
        inventory_digest = hashlib.sha256(
            json.dumps(inventory, sort_keys=True).encode()
        ).hexdigest()
        audit_root = processed / "source_audit"
        _plain_path(audit_root, data_root)
        audit_root.mkdir(exist_ok=True)
        # A unique immutable directory also makes a retry safe after interruption.
        audit = audit_root / f"{inventory_digest[:16]}-{uuid4().hex[:8]}"
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=audit_root))
        retained = []
        try:
            for entry in inventory:
                source = raw / entry["file"]
                if not _preserve(source):
                    continue
                relative = Path(entry["file"])
                if source.name == "manifest.jsonl":
                    relative = relative.with_suffix(relative.suffix + ".gz")
                target = staging / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                if source.name == "manifest.jsonl":
                    with source.open("rb") as incoming, target.open("wb") as outgoing:
                        with gzip.GzipFile(fileobj=outgoing, mode="wb", mtime=0) as zipped:
                            shutil.copyfileobj(incoming, zipped)
                else:
                    shutil.copyfile(source, target)
                    if checksum(target) != entry["sha256"]:
                        _fail(f"audit copy changed: {source}")
                retained.append({"file": str(relative), "sha256": checksum(target)})
            report = {
                "validated_at": utc_now(),
                "rows": rows,
                **output_hashes,
                "collection_complete": build_report["collection_complete"],
                "raw_files": len(inventory),
                "raw_bytes": sum(entry["bytes"] for entry in inventory),
                "inventory_sha256": inventory_digest,
                "inventory": inventory,
                "retained_provenance": retained,
                "audit_directory": str(audit.relative_to(processed)),
                "deleted_raw": False,
            }
            _write_json(staging / "cleanup_plan.json", report)
            staging.rename(audit)
        except BaseException:
            if staging.exists():
                shutil.rmtree(staging)
            raise
        # Move the complete owned tree together. A second preflight on that
        # private tree catches changes during validation before any unlink.
        quarantine = raw.with_name(f".speeches-cleanup-{uuid4().hex}")
        raw.rename(quarantine)
        try:
            if _inventory(quarantine) != inventory:
                _fail("source tree changed during cleanup validation")
        except BaseException:
            if not raw.exists():
                quarantine.rename(raw)
            raise
        for entry in inventory:
            (quarantine / entry["file"]).unlink()
        for folder in sorted(quarantine.iterdir()):
            folder.rmdir()
        quarantine.rmdir()
        report["deleted_raw"] = True
        report["deleted_at"] = utc_now()
        _write_json(processed / "cleanup_report.json", report)
        return report
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CheckFailed(f"Speech cleanup failed: {exc}") from exc
