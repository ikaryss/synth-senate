"""Collect the unchanged Senate members of public Congressional Record issues."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

import httpx
import pandas as pd
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from synth_senate.common.config import Settings
from synth_senate.common.http import (
    Downloader,
    DownloadError,
    InvalidResponse,
    NotFound,
    read_manifest,
    utc_now,
)
from synth_senate.speeches.parse import (
    CALENDAR_DATE,
    CLOCK,
    MONTHS,
    WEEKDAYS,
    book_key,
    calendar_dates,
    date_candidates,
    metadata_articles,
    package_date,
    page_order,
    printed_calendar_date,
    printed_date_from_text,
    source_articles,
)
from synth_senate.speeches.record import (
    NS,
    PAGE_MARKER,
    SEPARATOR,
    archive_dates,
    parse_speeches,
    record_text,
    sitemap_packages,
)

log = logging.getLogger(__name__)
ARCHIVE_URL = "https://www.senate.gov/legislative/LIS/floor_activity/all-floor-activity-files.htm"
GOVINFO_URL = "https://www.govinfo.gov"
ISSUE_VERSION = 1
# Bump when parser changes require recalculating cached counts/calendar coverage.
# This never invalidates the unchanged source members or requires another ZIP.
PARSER_VERSION = 4
SINE_DIE_CLOSING = re.compile(
    r"^ {0,2}(?:There being no objection,[ \t\n]+)?the Senate"
    rf"(?:,[ \t\n]+at[ \t\n]+{CLOCK},|[ \t\n]+\(at[ \t\n]+{CLOCK}\))?"
    r"[ \t\n]+adjourned[ \t\n]+sine[ \t\n]+die\.[ \t]*(?=\n|$)",
    re.IGNORECASE | re.MULTILINE,
)


def save_report(path: Path, report: dict) -> None:
    """Atomically replace collection bookkeeping, outside processed tables."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".part")
    temporary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def validate_mods(response: httpx.Response, package: str | None = None) -> None:
    """Reject HTTP-200 error pages before the downloader writes its cache."""
    try:
        root = ET.fromstring(response.content)
        if root.tag != f"{{{NS['m']}}}mods":
            raise ValueError("expected a MODS root element")
        if package is not None:
            metadata_articles(response.content.decode("utf-8-sig"), package)
    except (ET.ParseError, UnicodeError, ValueError) as exc:
        raise InvalidResponse(f"invalid GovInfo MODS: {exc}") from exc


def validate_zip(response: httpx.Response, package: str | None = None) -> None:
    """Check the central directory, CRCs, and MODS before accepting an archive."""
    try:
        with ZipFile(BytesIO(response.content)) as archive:
            bad_member = archive.testzip()
            if bad_member is not None:
                raise ValueError(f"bad CRC in {bad_member}")
            names = archive.namelist()
            mods = (
                f"{package}/mods.xml"
                if package
                else next((name for name in names if name.endswith("/mods.xml")), "")
            )
            if mods not in names:
                raise ValueError("missing issue MODS")
            validate_mods(httpx.Response(200, content=archive.read(mods)), package)
    except (BadZipFile, KeyError, RuntimeError, EOFError, ValueError) as exc:
        raise InvalidResponse(f"invalid Congressional Record ZIP: {exc}") from exc


def _validate_sitemap(response: httpx.Response) -> None:
    try:
        if not sitemap_packages(response.content.decode("utf-8-sig")):
            raise ValueError("no Congressional Record packages")
    except (UnicodeError, ValueError) as exc:
        raise InvalidResponse(f"invalid GovInfo sitemap: {exc}") from exc


def _validate_archive(response: httpx.Response) -> None:
    if not archive_dates(response.text):
        raise InvalidResponse("Senate archive has no Congressional Record links")


def _source_path(folder: Path, filename: str) -> Path:
    relative = Path(filename)
    if relative.is_absolute() or ".." in relative.parts:
        raise DownloadError(f"Unsafe source member path: {filename}")
    return folder / relative


def source_complete(folder: Path) -> bool:
    """A completion marker counts only while every recorded source still matches."""
    try:
        issue = json.loads((folder / "issue.json").read_text())
        if issue.get("version") != ISSUE_VERSION or issue.get("status") not in {
            "ok",
            "no-senate",
            "no-issue",
        }:
            return False
        records = read_manifest(folder)
        if not records or set(records) != set(issue["files"]):
            return False
        for filename, entry in records.items():
            path = _source_path(folder, filename)
            if not path.is_file() or path.stat().st_size != entry["bytes"]:
                return False
            if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                return False
        return True
    except (OSError, ValueError, KeyError, TypeError, DownloadError):
        return False


def _save_content(folder: Path, filename: str, content: bytes, entry: dict) -> None:
    """Save source bytes without rewriting existing, valid content files."""
    path = _source_path(folder, filename)
    digest = hashlib.sha256(content).hexdigest()
    previous = read_manifest(folder).get(filename)
    if previous and previous["sha256"] != digest:
        raise DownloadError(f"Previously collected source changed: {path}")
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".part")
        temporary.write_bytes(content)
        temporary.replace(path)
    record = {
        **entry,
        "file": filename,
        "bytes": len(content),
        "sha256": digest,
        "status": 200,
    }
    if previous != record:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "manifest.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")


def _parse_summary(
    package: str,
    xml: str,
    html: dict[str, str],
    pdf_text: dict[str, str],
    vote_dates: Mapping[tuple[int, int, int], str] | None,
) -> dict:
    articles = metadata_articles(xml, package)
    printed = calendar_dates(xml, package, html, pdf_text)
    dated_articles = source_articles(xml, package, html, pdf_text, vote_dates)
    turn_count = 0
    for article in dated_articles:
        resolved, unresolved = parse_speeches(html[article.granule_id], article)
        turn_count += len(resolved) + len(unresolved)
    if articles and not turn_count:
        log.warning(
            "%s has %d Senate articles but no speech turns; inspect its source HTML",
            package,
            len(articles),
        )
    return {
        "parser_version": PARSER_VERSION,
        "status": "ok" if articles else "no-senate",
        "senate_articles": len(articles),
        "speech_turns": turn_count,
        "book_dates": printed,
        "coverage_dates": sorted(set(printed.values()) | {a.date for a in dated_articles}),
    }


def _refresh_summary(folder: Path, vote_dates: Mapping[tuple[int, int, int], str] | None) -> dict:
    """Reparse verified cached members when code changes, without network I/O."""
    marker = folder / "issue.json"
    issue = json.loads(marker.read_text())
    if issue.get("parser_version") == PARSER_VERSION or issue["status"] == "no-issue":
        return issue
    xml = (folder / "mods.xml").read_text(encoding="utf-8-sig")
    html, pdf_text = {}, {}
    for name in issue["files"]:
        path = _source_path(folder, name)
        if name.startswith("html/") and name.endswith(".htm"):
            html[path.stem] = path.read_text(encoding="utf-8-sig")
        elif name.startswith("pdf/") and name.endswith(".pdf"):
            reader = PdfReader(path)
            if reader.pages:
                pdf_text[book_key(path.stem)] = reader.pages[0].extract_text()
    issue.update(_parse_summary(issue["package_id"], xml, html, pdf_text, vote_dates))
    save_report(marker, issue)
    log.info("Refreshed cached speech parsing for %s", issue["package_id"])
    return issue


def extract_issue(
    archive_path: Path,
    package: str,
    target: Path,
    retrieved_at: str,
    *,
    vote_dates: Mapping[tuple[int, int, int], str] | None = None,
) -> dict:
    """Save only Senate HTML, MODS, and any PDF actually needed to read a date.

    Every kept member is byte-for-byte identical to the issue ZIP. The caller
    owns the temporary ZIP and removes it after extraction, including on errors.
    """
    archive_url = f"{GOVINFO_URL}/content/pkg/{package}.zip"
    with ZipFile(archive_path) as archive:
        xml_bytes = archive.read(f"{package}/mods.xml")
        xml = xml_bytes.decode("utf-8-sig")
        metadata_articles(xml, package)
        members = {"mods.xml": xml_bytes}
        html = {}
        for item in ET.fromstring(xml).findall("m:relatedItem[@type='constituent']", NS):
            if item.findtext("m:extension/m:granuleClass", namespaces=NS) != "SENATE":
                continue
            granule = item.findtext("m:extension/m:accessId", namespaces=NS) or ""
            filename = f"html/{granule}.htm"
            content = archive.read(f"{package}/{filename}")
            members[filename] = content
            html[granule] = content.decode("utf-8-sig")
        pdf_text = {}
        for book, granules in date_candidates(xml, package).items():
            if any(printed_calendar_date(html[gid]) for gid in granules):
                continue
            for granule in granules:
                filename = f"pdf/{granule}.pdf"
                if f"{package}/{filename}" not in archive.namelist():
                    continue
                content = archive.read(f"{package}/{filename}")
                reader = PdfReader(BytesIO(content))
                if reader.pages and printed_date_from_text(text := reader.pages[0].extract_text()):
                    members[filename] = content
                    pdf_text[book] = text
                    break
        summary = _parse_summary(package, xml, html, pdf_text, vote_dates)
    for filename, content in sorted(members.items()):
        _save_content(
            target,
            filename,
            content,
            {
                "url": archive_url,
                "archive_url": archive_url,
                "member_path": f"{package}/{filename}",
                "retrieved_at": retrieved_at,
            },
        )
    issue = {
        "version": ISSUE_VERSION,
        "package_id": package,
        "date": package_date(package),
        **summary,
        "files": sorted(members),
        "retrieved_at": retrieved_at,
    }
    save_report(target / "issue.json", issue)
    return issue


def _save_no_senate(package: str, metadata: Path, folder: Path) -> dict:
    entry = read_manifest(metadata.parent)[metadata.name]
    _save_content(
        folder,
        "mods.xml",
        metadata.read_bytes(),
        {"url": entry["url"], "retrieved_at": entry["retrieved_at"]},
    )
    issue = {
        "version": ISSUE_VERSION,
        "parser_version": PARSER_VERSION,
        "package_id": package,
        "date": package_date(package),
        "status": "no-senate",
        "senate_articles": 0,
        "speech_turns": 0,
        "book_dates": {},
        "coverage_dates": [],
        "files": ["mods.xml"],
        "retrieved_at": entry["retrieved_at"],
    }
    save_report(folder / "issue.json", issue)
    return issue


def _metadata(downloader: Downloader, package: str, temporary: Path) -> Path:
    path = temporary / f"{package}.mods.xml"
    downloader.fetch(
        f"{GOVINFO_URL}/metadata/pkg/{package}/mods.xml",
        path,
        validate=lambda response: validate_mods(response, package),
    )
    return path


def _vote_dates(settings: Settings) -> dict[tuple[int, int, int], str] | None:
    path = settings.processed_dir("votes") / "rollcalls.parquet"
    if not path.is_file():
        return None
    try:
        votes = pd.read_parquet(path, columns=["congress", "session", "roll_number", "vote_date"])
        return {
            (int(row.congress), int(row.session), int(row.roll_number)): row.vote_date
            for row in votes.itertuples(index=False)
        }
    except (OSError, ValueError, KeyError) as exc:
        raise DownloadError(
            f"Cannot read official speech-calendar vote dates from {path}: {exc}"
        ) from exc


def _collect_issue(
    downloader: Downloader,
    package: str,
    folder: Path,
    temporary: Path,
    *,
    preflight: bool,
    vote_dates: Mapping[tuple[int, int, int], str] | None = None,
) -> dict:
    if source_complete(folder):
        return _refresh_summary(folder, vote_dates)
    if preflight:
        metadata = _metadata(downloader, package, temporary)
        if not metadata_articles(metadata.read_text(encoding="utf-8-sig"), package):
            return _save_no_senate(package, metadata, folder)
    archive = temporary / f"{package}.zip"
    try:
        downloader.fetch(
            f"{GOVINFO_URL}/content/pkg/{package}.zip",
            archive,
            validate=lambda response: validate_zip(response, package),
        )
        retrieved_at = read_manifest(temporary)[archive.name]["retrieved_at"]
        return extract_issue(archive, package, folder, retrieved_at, vote_dates=vote_dates)
    finally:
        archive.unlink(missing_ok=True)


def _no_issue_after_sine_die(
    downloader: Downloader, package: str, sources: Path, temporary: Path
) -> dict | None:
    """Resolve an archive-only dead link only with two saved official sources.

    A stripped floor XML alone proves nothing. Require the most recent Senate
    sitting to have adjourned sine die as well as a floor XML with no proceedings.
    """
    day = package_date(package)
    earlier = []
    for marker in sources.glob("*/issue.json"):
        issue = json.loads(marker.read_text())
        if issue.get("status") == "ok" and issue["date"] < day:
            earlier.append((issue["date"], marker.parent, issue))
    if not earlier:
        return None
    _, previous, issue = max(earlier, key=lambda item: item[0])
    if (date.fromisoformat(day) - date.fromisoformat(issue["date"])).days > 31:
        return None
    xml = (previous / "mods.xml").read_text(encoding="utf-8-sig")
    closings = [
        article
        for article in metadata_articles(xml, issue["package_id"])
        if article.category.upper() in {"ADJOURNMENT", "SINEDIE", "SINE DIE", "SINE_DIE"}
        or re.match(r"^(?:ADJOURNMENT\b|SINE\s+DIE\b)", article.title, re.IGNORECASE)
    ]
    if not closings:
        return None
    # Earlier speeches, quoted historical prose, and earlier adjournments in a
    # multi-book issue do not establish the close of the latest Senate sitting.
    closing = max(closings, key=lambda article: page_order(article.granule_id))
    evidence = previous / "html" / f"{closing.granule_id}.htm"
    text = record_text(evidence.read_text(encoding="utf-8-sig"))
    statement = SINE_DIE_CLOSING.search(text)
    if statement is None:
        return None
    if any(
        line.strip()
        and line.strip() != "f"
        and not PAGE_MARKER.fullmatch(line)
        and not SEPARATOR.fullmatch(line)
        for line in text[statement.end() :].splitlines()
    ):
        # A closing narrative reproduced before the actual close is not evidence.
        return None
    parsed = date.fromisoformat(day)
    filename = f"{parsed:%m_%d_%Y}_Senate_Floor.xml"
    url = f"https://www.senate.gov/legislative/LIS/floor_activity/{parsed.year}/{filename}"
    floor = sources.parent / "govinfo-index" / f"{day}-floor.xml"

    def validate_floor(response: httpx.Response) -> None:
        try:
            root = ET.fromstring(response.content)
        except ET.ParseError as exc:
            raise InvalidResponse("invalid Senate floor XML") from exc
        tags = {child.tag.rsplit("}", 1)[-1] for child in root}
        if (
            root.tag.rsplit("}", 1)[-1] not in {"daily_senate_floor_activity", "floor_activity"}
            or "convsched" not in tags
            or not tags.intersection({"date", "date_iso_8601"})
        ):
            raise InvalidResponse("expected dated Senate floor activity XML")

    try:
        downloader.fetch(url, floor, validate=validate_floor)
    except NotFound:
        return None
    try:
        validate_floor(httpx.Response(200, content=floor.read_bytes()))
    except InvalidResponse as exc:
        raise DownloadError(f"Cached Senate floor XML is invalid: {floor}: {exc}") from exc
    root = ET.fromstring(floor.read_bytes())
    tags = {child.tag.rsplit("}", 1)[-1] for child in root}
    if not tags <= {
        "congress",
        "session",
        "title",
        "date",
        "date_iso_8601",
        "convsched",
        "last_updated",
    }:
        return None
    stated_dates = set()
    for child in root:
        tag = child.tag.rsplit("}", 1)[-1]
        value = "".join(child.itertext()).strip()
        if tag == "date_iso_8601":
            try:
                stated_dates.add(date.fromisoformat(value).isoformat())
            except ValueError:
                return None
        elif tag == "date":
            match = re.fullmatch(CALENDAR_DATE, value, re.IGNORECASE)
            if match is None or match[2].upper() not in MONTHS:
                return None
            try:
                parsed_date = date(int(match[4]), MONTHS[match[2].upper()], int(match[3]))
            except ValueError:
                return None
            if WEEKDAYS[parsed_date.weekday()] != match[1].upper():
                return None
            stated_dates.add(parsed_date.isoformat())
    if stated_dates != {day}:
        return None
    schedule = " ".join(
        "".join(child.itertext()) for child in root if child.tag.rsplit("}", 1)[-1] == "convsched"
    )
    next_date = re.search(
        r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2}),?\s+(\d{4})\b",
        schedule,
        re.IGNORECASE,
    )
    if (
        next_date is None
        or date(int(next_date[3]), MONTHS[next_date[1].upper()], int(next_date[2])).isoformat()
        <= day
    ):
        return None
    folder = sources / package
    record = read_manifest(floor.parent)[floor.name]
    _save_content(
        folder,
        "floor.xml",
        floor.read_bytes(),
        {"url": url, "retrieved_at": record["retrieved_at"]},
    )
    previous_manifest = read_manifest(previous)
    evidence_record = previous_manifest[evidence.relative_to(previous).as_posix()]
    result = {
        "version": ISSUE_VERSION,
        "package_id": package,
        "date": day,
        "status": "no-issue",
        "senate_articles": 0,
        "speech_turns": 0,
        "coverage_dates": [],
        "files": ["floor.xml"],
        "retrieved_at": record["retrieved_at"],
        "reason": (
            "Archive link has no GovInfo issue; the latest Senate sitting adjourned "
            "sine die and the floor XML contains only a later reconvening notice."
        ),
        "evidence": [
            {
                "file": str(evidence.relative_to(sources)),
                "sha256": evidence_record["sha256"],
                "url": evidence_record["url"],
                "member_path": evidence_record.get("member_path"),
                "category": closing.category,
                "title": closing.title,
            },
            {"file": f"{package}/floor.xml", "url": url, "sha256": record["sha256"]},
        ],
    }
    save_report(folder / "issue.json", result)
    log.warning("%s: no issue after documented sine-die adjournment (%s)", package, evidence.name)
    return result


def collect(
    settings: Settings,
    start: str | None = None,
    end: str | None = None,
    *,
    downloader: Downloader | None = None,
) -> dict:
    """Refresh discovery and collect missing sources; never narrow saved coverage."""
    today = datetime.now(ZoneInfo("America/Detroit")).date()
    try:
        first = date.fromisoformat(start or settings.scope_start)
        last = date.fromisoformat(end) if end is not None else today
    except ValueError as exc:
        raise DownloadError(f"Invalid speech date: {exc}") from exc
    if first > last or last > today:
        raise DownloadError("Speech range must be ordered and cannot end in the future")
    start, end = first.isoformat(), last.isoformat()
    owned = downloader is None
    downloader = downloader or Downloader(settings.user_agent, settings.delay_seconds, timeout=180)
    vote_dates = _vote_dates(settings)
    base = settings.data_dir / "raw" / "speeches"
    index = settings.raw_dir("speeches", "govinfo-index")
    sources = settings.raw_dir("speeches", "govinfo")
    report_path = base / "collection.json"
    try:
        old = json.loads(report_path.read_text()) if report_path.exists() else {}
    except (OSError, ValueError) as exc:
        raise DownloadError(
            f"Cannot read speech collection bookkeeping {report_path}: {exc}"
        ) from exc
    entries = {entry["package_id"]: entry for entry in old.get("packages", [])}
    report = {
        "start": min(start, old.get("start", start)),
        "end": max(end, old.get("end", end)),
        "requested_start": start,
        "requested_end": end,
        "collected_at": utc_now(),
        "discovery_complete": False,
        "complete": False,
        "packages": [],
    }

    def save() -> None:
        report["packages"] = [entries[key] for key in sorted(entries)]
        save_report(report_path, report)

    try:
        with tempfile.TemporaryDirectory(prefix="synth-senate-speeches-") as temp:
            temporary = Path(temp)
            discovery_first = max(
                date.fromisoformat(settings.scope_start), first - timedelta(days=7)
            )
            packages = set()
            for year in range(discovery_first.year, last.year + 1):
                path = index / f"CREC_{year}_sitemap.xml"
                try:
                    downloader.fetch(
                        f"{GOVINFO_URL}/sitemap/CREC_{year}_sitemap.xml",
                        path,
                        force=True,
                        validate=_validate_sitemap,
                    )
                except NotFound as exc:
                    raise DownloadError(f"GovInfo package discovery unavailable: {exc}") from exc
                packages.update(sitemap_packages(path.read_text(encoding="utf-8-sig")))
            archive = index / "senate-floor-archive.htm"
            try:
                downloader.fetch(ARCHIVE_URL, archive, force=True, validate=_validate_archive)
            except NotFound as exc:
                raise DownloadError(f"Senate floor discovery unavailable: {exc}") from exc
            floor_days = set(archive_dates(archive.read_text(encoding="utf-8-sig")))
            saved_packages = {
                marker.parent.name
                for marker in sources.glob("*/issue.json")
                if json.loads(marker.read_text()).get("status") in {"ok", "no-senate"}
            }
            for year in range(first.year, last.year + 1):
                day = f"{year}-01-03"
                known = (
                    packages
                    | saved_packages
                    | {
                        package
                        for package, entry in entries.items()
                        if entry["status"] in {"ok", "no-senate"}
                    }
                )
                if not start <= day <= end or any(package_date(p) == day for p in known):
                    continue
                for volume in (year - 1855, year - 1854):
                    package = f"CREC-{day}-v{volume}"
                    try:
                        _metadata(downloader, package, temporary)
                    except NotFound:
                        continue
                    packages.add(package)
            selected = {
                p for p in packages if discovery_first.isoformat() <= package_date(p) <= end
            }
            # Build uses all saved sources. Rehydrate earlier sources too if the last
            # successful build removed content under the speeches retention exception.
            selected.update(
                package
                for package, entry in entries.items()
                if entry["status"] in {"ok", "no-senate", "error"} and not entry.get("archive_only")
            )
            selected.update(saved_packages)
            report["discovery_complete"] = True
            report["expected_packages"] = len(selected)
            save()
            log.info("Checking %d Record packages from GovInfo", len(selected))
            for number, package in enumerate(sorted(selected), 1):
                try:
                    entry = _collect_issue(
                        downloader,
                        package,
                        sources / package,
                        temporary,
                        preflight=package_date(package) not in floor_days,
                        vote_dates=vote_dates,
                    )
                except (
                    NotFound,
                    DownloadError,
                    BadZipFile,
                    KeyError,
                    ValueError,
                    PyPdfError,
                ) as exc:
                    entry = {
                        "package_id": package,
                        "date": package_date(package),
                        "status": "error",
                        "error": str(exc),
                    }
                    log.error("%s: %s", package, exc)
                    entries[package] = entry
                    if isinstance(exc, DownloadError) and any(
                        status in str(exc) for status in ("HTTP 403", "HTTP 429")
                    ):
                        raise
                entries[package] = entry
                if number % 25 == 0 or entry["status"] == "error":
                    log.info("Checked %d/%d Record packages", number, len(selected))
                    save()
            covered = {}
            for package, entry in entries.items():
                if entry["status"] == "ok":
                    for day in entry.get("coverage_dates", []):
                        covered.setdefault(day, []).append(package)
            fallback_days = {day for day in floor_days if start <= day <= end}
            fallback_days.update(
                entry["date"]
                for entry in entries.values()
                if entry["status"] in {"covered", "no-issue"} or entry.get("archive_only")
            )
            for day in sorted(fallback_days):
                if any(package_date(package) == day for package in selected):
                    continue
                package = f"CREC-{day}"
                if day in covered:
                    entries[package] = {
                        "package_id": package,
                        "date": day,
                        "status": "covered",
                        "covered_by": sorted(covered[day]),
                    }
                    continue
                try:
                    if source_complete(sources / package):
                        entry = json.loads((sources / package / "issue.json").read_text())
                    else:
                        try:
                            entry = _collect_issue(
                                downloader,
                                package,
                                sources / package,
                                temporary,
                                preflight=False,
                                vote_dates=vote_dates,
                            )
                        except NotFound:
                            entry = _no_issue_after_sine_die(
                                downloader, package, sources, temporary
                            )
                            if entry is None:
                                raise
                except (
                    NotFound,
                    DownloadError,
                    BadZipFile,
                    KeyError,
                    ValueError,
                    PyPdfError,
                ) as exc:
                    entry = {
                        "package_id": package,
                        "date": day,
                        "status": "error",
                        "error": str(exc),
                        "archive_only": True,
                    }
                    log.error("Archive fallback %s: %s", package, exc)
                entries[package] = entry
                if entry["status"] == "ok":
                    for found_day in entry.get("coverage_dates", []):
                        covered.setdefault(found_day, []).append(package)
                save()
            report["complete"] = all(entry["status"] != "error" for entry in entries.values())
    finally:
        save()
        if owned:
            downloader.close()
    if not report["complete"]:
        raise DownloadError(f"Incomplete speech collection; inspect {report_path}")
    log.info(
        "Speech collection complete: %d saved issues, %d archive dates covered by an earlier issue",
        sum(entry["status"] == "ok" for entry in entries.values()),
        sum(entry["status"] == "covered" for entry in entries.values()),
    )
    return report
