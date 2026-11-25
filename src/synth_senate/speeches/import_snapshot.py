"""Import yesterday's parsed CSV snapshot without pretending it is raw HTML."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

from synth_senate.common.config import Settings
from synth_senate.common.http import read_manifest, utc_now


def checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def multibook_packages(settings: Settings) -> set[str]:
    """Legacy CSV lost per-article dates; reread MODS for its multi-book issues."""
    csv.field_size_limit(sys.maxsize)
    result = set()
    for audit in settings.raw_dir("speeches", "legacy-csv").glob("*.sources.jsonl.gz"):
        stem = audit.name.removesuffix(".sources.jsonl.gz")
        for suffix in (".csv", ".unresolved.csv"):
            with (audit.parent / f"{stem}{suffix}").open(
                encoding="utf-8-sig", newline=""
            ) as stream:
                for row in csv.DictReader(stream):
                    match = re.search(r"-pt(\d+)-", row["granule_id"])
                    if match and int(match[1]) > 1:
                        result.add(row["package_id"])
    return result


def import_snapshot(settings: Settings, csv_path: Path) -> Path:
    """Copy the original export and its audit unchanged, atomically and once."""
    csv_path = csv_path.resolve()
    suffixes = [
        ".csv",
        ".unresolved.csv",
        ".coverage.csv",
        ".errors.csv",
        ".manifest.json",
        ".sources.jsonl.gz",
    ]
    sources = [csv_path.with_suffix(suffix) for suffix in suffixes]
    for source in sources:
        if not source.is_file():
            raise FileNotFoundError(f"Legacy snapshot requires {source}")
    metadata = json.loads(csv_path.with_suffix(".manifest.json").read_text())
    if (
        metadata.get("filters")
        != {
            "speaking_only": False,
            "exclude_inserted": False,
            "exclude_procedural": False,
            "exclude_submitted": False,
        }
        or metadata.get("limited_dates") is not None
    ):
        raise ValueError("Only an unfiltered legacy snapshot can supply coverage")
    folder = settings.raw_dir("speeches", "legacy-csv")
    folder.mkdir(parents=True, exist_ok=True)
    records = read_manifest(folder)
    for source in sources:
        dest = folder / source.name
        digest = checksum(source)
        if dest.exists():
            if checksum(dest) != digest or records.get(dest.name, {}).get("sha256") != digest:
                raise ValueError(f"Snapshot differs from retained source: {dest}")
            continue
        temporary = dest.with_suffix(dest.suffix + ".part")
        shutil.copyfile(source, temporary)
        temporary.replace(dest)
        record = {
            "url": source.as_uri(),
            "file": dest.name,
            "status": "local-import",
            "bytes": dest.stat().st_size,
            "sha256": digest,
            "retrieved_at": utc_now(),
            "source_kind": "legacy parsed CSV, not original GovInfo HTML",
            "original_export_created_at": metadata["created_at_utc"],
        }
        with (folder / "manifest.jsonl").open("a") as stream:
            stream.write(json.dumps(record) + "\n")
    return folder / csv_path.name
