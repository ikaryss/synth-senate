"""Build the six-column speeches table, checking every row before writing."""

from __future__ import annotations

import csv
import gzip
import json
import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import pandas as pd
import pyarrow as pa
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from synth_senate.common import checks
from synth_senate.common.config import Settings
from synth_senate.common.http import read_manifest, utc_now
from synth_senate.common.tables import read_table, write_table
from synth_senate.speeches.collect import legacy_packages, save_report
from synth_senate.speeches.date_audit import build_date_audit
from synth_senate.speeches.import_snapshot import checksum, multibook_packages
from synth_senate.speeches.parse import (
    book_key,
    calendar_dates,
    date_candidates,
    metadata_articles,
    printed_calendar_date,
    printed_date_from_text,
    table_row,
    zip_turns,
)

log = logging.getLogger(__name__)
SCHEMA = pa.schema(
    [
        pa.field("speech_id", pa.string(), nullable=False),
        pa.field("bioguide_id", pa.string()),
        pa.field("speech_date", pa.string(), nullable=False),
        pa.field("title", pa.string()),
        pa.field("text", pa.string(), nullable=False),
        pa.field("mentioned_measure_ids", pa.list_(pa.string())),
    ]
)


def verified_manifest(folder: Path) -> dict:
    records = read_manifest(folder)
    for name, record in records.items():
        path = folder / name
        if not path.is_file() or checksum(path) != record["sha256"]:
            raise checks.CheckFailed(f"Source missing or checksum changed: {path}")
        stamp = datetime.fromisoformat(record["retrieved_at"])
        if stamp.utcoffset() != timedelta(0):
            raise checks.CheckFailed(f"Source retrieval timestamp must be UTC: {path}")
    return records


def legacy_rows(settings: Settings, canonical: set[str]):
    csv.field_size_limit(sys.maxsize)
    folder = settings.raw_dir("speeches", "legacy-csv")
    records = verified_manifest(folder)
    correction_dates = {}
    index = settings.raw_dir("speeches", "govinfo-index")
    index_records = verified_manifest(index)
    date_folder = settings.raw_dir("speeches", "govinfo-dates")
    date_records = verified_manifest(date_folder)
    multibook = multibook_packages(settings)
    for package in multibook:
        mods = index / f"{package}.mods.xml"
        if mods.name not in index_records:
            raise checks.CheckFailed(f"Collect multi-book article dates first: {package}")
        xml = mods.read_text()
        html = {}
        candidates = date_candidates(xml, package)
        for granules in candidates.values():
            for granule in granules:
                path = date_folder / f"{package}__{granule}.htm"
                if path.name not in date_records:
                    raise checks.CheckFailed(f"Collect printed calendar date first: {path.name}")
                html[granule] = path.read_text()
        pdf_text = {}
        for book, granules in candidates.items():
            if any(printed_calendar_date(html[gid]) for gid in granules):
                continue
            for granule in granules:
                path = date_folder / f"{package}__{granule}.pdf"
                if path.name not in date_records:
                    continue
                reader = PdfReader(path)
                if reader.pages and printed_date_from_text(text := reader.pages[0].extract_text()):
                    pdf_text[book] = text
                    break
        days = calendar_dates(xml, package, html, pdf_text)
        for article in metadata_articles(xml, package):
            correction_dates[(package, article.granule_id)] = days[book_key(article.granule_id)]
    for audit in sorted(folder.glob("*.sources.jsonl.gz")):
        stem = audit.name.removesuffix(".sources.jsonl.gz")
        times = {}
        with gzip.open(audit, "rt", encoding="utf-8") as stream:
            for line in stream:
                record = json.loads(line)
                times[record["url"]] = record["downloaded_at_utc"]
        metadata = json.loads((folder / f"{stem}.manifest.json").read_text())
        for suffix, expected in (
            (".csv", metadata["speech_rows"]),
            (".unresolved.csv", metadata["unresolved_rows"]),
        ):
            path = folder / f"{stem}{suffix}"
            if path.name not in records:
                raise checks.CheckFailed(f"Snapshot has no provenance: {path}")
            count = 0
            with path.open(encoding="utf-8-sig", newline="") as stream:
                for row in csv.DictReader(stream):
                    retrieved = times.get(row["source_url"])
                    if not retrieved:
                        raise checks.CheckFailed(f"No original retrieval date: {row['source_url']}")
                    if row["package_id"] in multibook:
                        row["date"] = correction_dates[(row["package_id"], row["granule_id"])]
                    yield table_row(row, canonical, retrieved)
                    count += 1
            if count != expected:
                raise checks.CheckFailed(
                    f"Snapshot row count differs for {path}: {count}/{expected}"
                )


def validate(df: pd.DataFrame, canonical: set[str]) -> None:
    checks.not_null(df, ["speech_id", "speech_date", "text", "_retrieved_at"], "speeches")
    checks.unique(df, ["speech_id"], "speeches")
    checks.exists_in(df, "bioguide_id", canonical, "speeches")
    for col in ["speech_id", "speech_date", "text", "title", "bioguide_id"]:
        if (
            df[col]
            .dropna()
            .map(lambda value: not isinstance(value, str) or not value.strip())
            .any()
        ):
            raise checks.CheckFailed(f"speeches: empty or non-string {col}")
    for value in df["speech_date"].unique():
        if date.fromisoformat(value).isoformat() != value:
            raise checks.CheckFailed(f"speeches: non-ISO date {value}")
    checks.not_after(df, "speech_date", "_retrieved_at", "speeches")


def build(settings: Settings, *, allow_incomplete: bool = False, csv_export: bool = False) -> Path:
    senators = read_table(settings.processed_dir("senators") / "senators.parquet")
    canonical = set(senators["bioguide_id"].dropna())
    if not canonical:
        raise checks.CheckFailed("Canonical senators table is empty")
    folder = settings.raw_dir("speeches", "govinfo-zip")
    report_path = folder / "collection.json"
    if not report_path.exists():
        raise FileNotFoundError("Run collect speeches before build speeches")
    collection = json.loads(report_path.read_text())
    statuses = {entry["status"] for entry in collection["packages"]}
    if statuses - {"ok", "legacy-csv", "no-senate", "error"}:
        raise checks.CheckFailed(f"Unknown speech package status: {statuses}")
    if collection["complete"] and ("error" in statuses or collection.get("legacy_calendar_errors")):
        raise checks.CheckFailed("Complete speech collection still contains source/date errors")
    if collection["complete"] and not collection.get("discovery_complete"):
        raise checks.CheckFailed("Speech discovery is incomplete")
    if collection["complete"] and collection.get(
        "expected_packages", len(collection["packages"])
    ) != len(collection["packages"]):
        raise checks.CheckFailed("Speech collection package count is incomplete")
    if not collection["complete"] and not allow_incomplete:
        raise checks.CheckFailed("Speech collection is incomplete; inspect raw collection.json")
    try:
        rows = list(legacy_rows(settings, canonical))
        records = verified_manifest(folder)
        index = settings.raw_dir("speeches", "govinfo-index")
        index_records = verified_manifest(index)
        imported = legacy_packages(settings)
        for entry in collection["packages"]:
            if entry["status"] == "legacy-csv" and entry["package_id"] not in imported:
                raise checks.CheckFailed(f"Unverified legacy package: {entry['package_id']}")
            if entry["status"] == "no-senate":
                package = entry["package_id"]
                mods = index / f"{package}.mods.xml"
                if mods.name not in index_records or metadata_articles(mods.read_text(), package):
                    raise checks.CheckFailed(f"Unverified no-Senate package: {package}")
            if entry["status"] != "ok":
                continue
            package = entry["package_id"]
            path = folder / f"{package}.zip"
            if path.name not in records:
                raise checks.CheckFailed(f"Source has no provenance: {path}")
            with ZipFile(path) as zipped:
                rows.extend(
                    table_row(row, canonical, records[path.name]["retrieved_at"])
                    for row in zip_turns(zipped, package)
                )
        df = pd.DataFrame(rows, columns=[*SCHEMA.names, "_retrieved_at"])
        df = df[(df.speech_date >= collection["start"]) & (df.speech_date <= collection["end"])]
        if df.empty:
            raise checks.CheckFailed("No speech turns in the collected range")
        validate(df, canonical)
        date_audit = build_date_audit(df)
    except (ValueError, KeyError, BadZipFile, PyPdfError) as exc:
        raise checks.CheckFailed(f"Invalid speech source: {exc}") from exc
    df = df.sort_values(["speech_date", "speech_id"], kind="stable").reset_index(drop=True)
    dest = settings.processed_dir("speeches") / "speeches.parquet"
    write_table(df, SCHEMA, dest)
    if csv_export:
        temporary = dest.with_suffix(".csv.part")
        df[SCHEMA.names].to_csv(temporary, index=False)
        temporary.replace(dest.with_suffix(".csv"))
    date_audit_path = dest.parent / "date_audit.json"
    save_report(date_audit_path, date_audit)
    report = {
        "built_at": utc_now(),
        "parser_segmentation": "senate-record-v1",
        "start": collection["start"],
        "end": collection["end"],
        "collection_complete": collection["complete"],
        "rows": len(df),
        "senators": df.bioguide_id.nunique(),
        "null_speakers": int(df.bioguide_id.isna().sum()),
        "article_date_differs_from_package_rows": int(
            (df.speech_date != df.speech_id.str.extract(r"^CREC-(\d{4}-\d{2}-\d{2})")[0]).sum()
        ),
        "first_speech": df.speech_date.min(),
        "last_speech": df.speech_date.max(),
        "parquet_bytes": dest.stat().st_size,
        "parquet_sha256": checksum(dest),
        "csv_sha256": checksum(dest.with_suffix(".csv")) if csv_export else None,
        "collection_sha256": checksum(report_path),
        "raw_manifest_sha256": {
            str(path.relative_to(settings.raw_dir("speeches", ""))): checksum(path)
            for path in sorted(settings.raw_dir("speeches", "").rglob("manifest.jsonl"))
        },
        "calendar_date_convention": (
            "Printed Senate calendar/session date; exact speech times are unavailable. "
            "Overnight proceedings may extend into the next calendar day."
        ),
        "date_audit_file": date_audit_path.name,
        "date_audit_sha256": checksum(date_audit_path),
        "known_ambiguous_calendar_date_turns": date_audit["affected_turn_count"],
        "canonical_senators_sha256": checksum(
            settings.processed_dir("senators") / "senators.parquet"
        ),
        "source_errors": [p for p in collection["packages"] if p["status"] == "error"],
        "legacy_original_html_retained": False,
        "interpretation": (
            "Attributed Record turns, including procedural, submitted and quoted text; "
            "edited publication, not a certified verbatim audio transcript."
        ),
        "mentioned_measure_ids": "Not extracted; null throughout",
    }
    save_report(dest.parent / "build_report.json", report)
    log.info("Built %d turns (%d null speakers), %s", len(df), report["null_speakers"], dest)
    return dest
