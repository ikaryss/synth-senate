"""Build speech turns from verified GovInfo members, then discard source content."""

from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath
from xml.etree.ElementTree import ParseError

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from synth_senate.common import checks
from synth_senate.common.config import Settings
from synth_senate.common.http import read_manifest, utc_now
from synth_senate.common.tables import read_table, write_table
from synth_senate.speeches.parse import (
    article_turns,
    book_key,
    book_signature,
    is_vote_announcement,
    package_date,
    source_articles,
    table_row,
)
from synth_senate.speeches.record import record_text

log = logging.getLogger(__name__)
# GovInfo may tag an amendment's author as SPEAKING in a document-only issue.
# These categories publish amendment text rather than named floor dialogue.
DOCUMENT_CATEGORIES = {"SAMENDMENTTEXT", "SAMENDMENTTEXTIND"}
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


def verified_members(
    folder: Path, *, require_mods: bool = True, allow_missing: bool = False
) -> dict[str, dict]:
    """Verify retained members; list-file disposal may skip already absent files."""
    records = read_manifest(folder)
    if folder.is_symlink():
        raise checks.CheckFailed(f"Unsafe speech source folder: {folder}")
    if not records or (require_mods and "mods.xml" not in records):
        raise checks.CheckFailed(f"Source MODS has no provenance: {folder}")
    verified = {}
    for name, record in records.items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise checks.CheckFailed(f"Unsafe speech source path: {name}")
        path = folder / name
        if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
            raise checks.CheckFailed(f"Unsafe speech source path: {path}")
        if allow_missing and not path.exists():
            continue
        if not path.is_file():
            raise checks.CheckFailed(f"Source missing; run collect speeches again: {path}")
        content = path.read_bytes()
        if (
            len(content) != record["bytes"]
            or hashlib.sha256(content).hexdigest() != record["sha256"]
        ):
            raise checks.CheckFailed(f"Source checksum changed: {path}")
        stamp = datetime.fromisoformat(record["retrieved_at"])
        if stamp.utcoffset() != timedelta(0):
            raise checks.CheckFailed(f"Source retrieval timestamp must be UTC: {path}")
        verified[name] = record
    return verified


def validate(
    df: pd.DataFrame, canonical: set[str], affiliations: pd.DataFrame | None = None
) -> None:
    checks.not_null(df, ["speech_id", "speech_date", "text", "_retrieved_at"], "speeches")
    checks.unique(df, ["speech_id"], "speeches")
    checks.exists_in(df, "bioguide_id", canonical, "speeches")
    for column in ["speech_id", "speech_date", "text", "title", "bioguide_id"]:
        values = df[column].dropna()
        if values.map(lambda value: not isinstance(value, str) or not value.strip()).any():
            raise checks.CheckFailed(f"speeches: empty or non-string {column}")
    for value in df["speech_date"].unique():
        if date.fromisoformat(value).isoformat() != value:
            raise checks.CheckFailed(f"speeches: non-ISO date {value}")
    checks.not_after(df, "speech_date", "_retrieved_at", "speeches")
    long = df[df.text.str.len() > 500]
    duplicates = long.duplicated(["bioguide_id", "speech_date", "text"], keep=False)
    if duplicates.any():
        raise checks.CheckFailed(
            "Duplicate long speech text: " + ", ".join(long.loc[duplicates, "speech_id"].head())
        )
    if affiliations is not None:
        periods = {
            key: list(zip(group.valid_from, group.valid_to, strict=True))
            for key, group in affiliations.groupby("bioguide_id")
        }
        pairs = df[["bioguide_id", "speech_date"]].dropna().drop_duplicates()
        for senator, day in pairs.itertuples(index=False, name=None):
            if not any(start <= day < end for start, end in periods.get(senator, [])):
                raise checks.CheckFailed(f"Speech outside Senate service: {senator} on {day}")


def _sources(settings: Settings, canonical: set[str], vote_dates: dict):
    root = settings.raw_dir("speeches", "govinfo")
    folders = sorted(
        root.glob("CREC-*"), key=lambda path: (package_date(path.name), len(path.name), path.name)
    )
    aliased_days = {
        day
        for day, count in Counter(package_date(path.name) for path in folders).items()
        if count > 1
    }
    seen_granules = set()
    seen_books = set()
    for folder in folders:
        if not folder.is_dir():
            continue
        package = folder.name
        marker = json.loads((folder / "issue.json").read_text())
        if marker["status"] == "no-issue":
            verified_members(folder, require_mods=False)
            continue
        if marker["status"] not in {"ok", "no-senate"}:
            raise checks.CheckFailed(f"Incomplete speech issue: {package}")
        records = verified_members(folder)
        if set(records) != set(marker["files"]):
            raise checks.CheckFailed(f"Speech issue member list differs: {package}")
        xml = (folder / "mods.xml").read_text(encoding="utf-8-sig")
        html = {
            Path(name).stem: (folder / name).read_text(encoding="utf-8-sig")
            for name in records
            if name.startswith("html/") and name.endswith(".htm")
        }
        pdf_text = {}
        for name in records:
            if name.startswith("pdf/") and name.endswith(".pdf"):
                reader = PdfReader(folder / name)
                if reader.pages:
                    pdf_text[book_key(Path(name).stem)] = reader.pages[0].extract_text()
        articles = source_articles(xml, package, html, pdf_text, vote_dates=vote_dates)
        count = 0
        duplicate_granules = 0
        if package_date(package) in aliased_days:
            dates = {article.granule_id: article.date for article in articles}
            retained = []
            for book in sorted({book_key(article.granule_id) for article in articles}):
                book_articles = [a for a in articles if book_key(a.granule_id) == book]
                signature = book_signature(xml, package, book, html, dates_by_granule=dates)
                if signature in seen_books:
                    duplicate_granules += len(book_articles)
                    log.info("Skipped equivalent printed book %s/%s", package, book)
                else:
                    seen_books.add(signature)
                    retained.extend(book_articles)
            articles_to_parse = retained
        else:
            articles_to_parse = articles
        for article in sorted(articles_to_parse, key=lambda item: item.granule_id):
            if article.granule_id in seen_granules:
                duplicate_granules += 1
                continue
            seen_granules.add(article.granule_id)
            name = f"html/{article.granule_id}.htm"
            if name not in records:
                raise checks.CheckFailed(f"Article has no manifest record: {package}/{name}")
            vote_text = None
            for row in article_turns(html[article.granule_id], article):
                count += 1
                converted = table_row(row, canonical, records[name]["retrieved_at"])
                converted["_insertion_request"] = bool(row.get("_insertion_request"))
                converted["_vote_announcement"] = False
                if (
                    len(converted["text"]) > 500
                    and article.category in {"SCLOTURE", "SEXECCAL", "SEXECSESSION"}
                    and converted["text"].startswith(
                        ("The following Senators are necessarily absent:", "I announce that ")
                    )
                ):
                    if vote_text is None:
                        vote_text = record_text(html[article.granule_id])
                    converted["_vote_announcement"] = is_vote_announcement(
                        converted["text"], article.category, vote_text
                    )
                yield converted
        if articles and not count and not duplicate_granules:
            log.warning(
                "Senate issue produced ZERO turns: %s (%d articles)", package, len(articles)
            )
            if any(
                article.members and article.category not in DOCUMENT_CATEGORIES
                for article in articles
            ):
                raise checks.CheckFailed(f"Senate issue has speakers but zero turns: {package}")
        if duplicate_granules:
            log.info("Skipped %d previously parsed granules in %s", duplicate_granules, package)


def deduplicate_repeated_turns(df: pd.DataFrame) -> pd.DataFrame:
    """Collapse only proven document introductions or procedural absence notices."""
    keys = ["bioguide_id", "speech_date", "text"]
    candidates = df.loc[(df.text.str.len() > 500) & df.bioguide_id.notna()]
    candidates = candidates.loc[candidates.duplicated(keys, keep=False)]
    if candidates.empty:
        return df
    evidence = candidates.groupby(keys, dropna=False)[
        ["_insertion_request", "_vote_announcement"]
    ].transform("all")
    proven = evidence.any(axis=1)
    repeated = proven & candidates.duplicated(keys)
    for flag, label in [
        ("_insertion_request", "introductions to inserted documents"),
        ("_vote_announcement", "procedural absence announcements"),
    ]:
        count = (repeated & evidence[flag]).sum()
        if count:
            log.info("Omitted %d repeated %s", count, label)
    return df.drop(index=candidates.index[repeated]).copy()


def _discard_sources(settings: Settings) -> None:
    """Dispose of verified manifest members only, retaining their provenance."""
    root = settings.raw_dir("speeches", "govinfo")
    # Verify the entire disposal list before deleting even the first file.
    paths = [
        folder / name
        for folder in sorted(root.glob("CREC-*"))
        if folder.is_dir()
        for name in verified_members(folder, require_mods=False)
    ]
    index = settings.raw_dir("speeches", "govinfo-index")
    if (index / "manifest.jsonl").exists():
        paths.extend(
            index / name for name in verified_members(index, require_mods=False, allow_missing=True)
        )
    size = sum(path.stat().st_size for path in paths)
    for path in paths:
        path.unlink()
    log.info(
        "Discarded %d speech source members (%.3f GB); retained manifests", len(paths), size / 1e9
    )


def build(settings: Settings, *, discard_sources: bool = True) -> Path:
    """Read all collected sources, never an earlier export or the last run's range."""
    senators = read_table(settings.processed_dir("senators") / "senators.parquet")
    affiliations = read_table(settings.processed_dir("senators") / "affiliations.parquet")
    rollcalls = read_table(settings.processed_dir("votes") / "rollcalls.parquet")
    canonical = set(senators.bioguide_id.dropna())
    if not canonical:
        raise checks.CheckFailed("Canonical senators table is empty")
    if rollcalls.empty:
        raise checks.CheckFailed(
            "Official rollcalls table is empty; download it before building speeches"
        )
    vote_dates = {
        (int(row.congress), int(row.session), int(row.roll_number)): row.vote_date
        for row in rollcalls.itertuples(index=False)
    }
    report_path = settings.raw_dir("speeches", "") / "collection.json"
    if not report_path.exists():
        raise FileNotFoundError("Run collect speeches before build speeches")
    try:
        collection = json.loads(report_path.read_text())
        if not collection.get("complete") or not collection.get("discovery_complete"):
            raise checks.CheckFailed("Speech collection is incomplete; run collect speeches again")
        entries = collection.get("packages", [])
        if not entries or any(
            entry["status"] not in {"ok", "no-senate", "covered", "no-issue"} for entry in entries
        ):
            raise checks.CheckFailed("Speech collection contains source errors")
        for entry in entries:
            if (
                entry["status"] in {"ok", "no-senate", "no-issue"}
                and not (
                    settings.raw_dir("speeches", "govinfo", entry["package_id"]) / "issue.json"
                ).is_file()
            ):
                raise checks.CheckFailed(f"Missing speech issue: {entry['package_id']}")
        rows = list(_sources(settings, canonical, vote_dates))
        df = pd.DataFrame(
            rows,
            columns=[*SCHEMA.names, "_retrieved_at", "_insertion_request", "_vote_announcement"],
        )
        df = df[df.speech_date >= date.fromisoformat(settings.scope_start).isoformat()]
        if df.empty:
            raise checks.CheckFailed("No speech turns in the collected sources")
        df = deduplicate_repeated_turns(df)
        validate(df, canonical, affiliations)
    except (ValueError, KeyError, TypeError, ParseError, PyPdfError) as exc:
        raise checks.CheckFailed(f"Invalid speech source: {exc}") from exc
    df = df.sort_values(["speech_date", "speech_id"], kind="stable").reset_index(drop=True)
    dest = settings.processed_dir("speeches") / "speeches.parquet"
    write_table(df, SCHEMA, dest)
    # Check the actual persisted table before discarding the only local source copy.
    stored = pq.read_table(dest)
    expected = pa.Table.from_pandas(df[SCHEMA.names], schema=SCHEMA, preserve_index=False)
    if not stored.equals(expected):
        raise checks.CheckFailed("Written speeches table differs; source cache retained")
    log.info(
        "Built %d turns, %d senators, %d null speakers, %s to %s; %.3f GB: %s",
        len(df),
        df.bioguide_id.nunique(),
        df.bioguide_id.isna().sum(),
        df.speech_date.min(),
        df.speech_date.max(),
        dest.stat().st_size / 1e9,
        dest,
    )
    if discard_sources:
        try:
            _discard_sources(settings)
        except (ValueError, KeyError, TypeError) as exc:
            raise checks.CheckFailed(
                f"Invalid speech manifest; source cache retained: {exc}"
            ) from exc
        collection["sources_discarded_at"] = utc_now()
        temporary = report_path.with_suffix(".json.part")
        temporary.write_text(json.dumps(collection, indent=2) + "\n")
        temporary.replace(report_path)
    return dest
