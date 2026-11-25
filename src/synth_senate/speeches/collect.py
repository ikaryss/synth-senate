"""Collect unchanged official issue ZIPs with the shared, serial downloader."""

from __future__ import annotations

import csv
import json
import logging
from datetime import date, datetime, timedelta
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from synth_senate.common.config import Settings
from synth_senate.common.http import Downloader, DownloadError, NotFound, utc_now
from synth_senate.speeches.import_snapshot import multibook_packages
from synth_senate.speeches.parse import (
    calendar_dates,
    date_candidates,
    metadata_articles,
    package_date,
    printed_calendar_date,
    printed_date_from_text,
    zip_articles,
    zip_turns,
)
from synth_senate.speeches.record import archive_dates, sitemap_packages

log = logging.getLogger(__name__)
ARCHIVE_URL = "https://www.senate.gov/legislative/LIS/floor_activity/all-floor-activity-files.htm"


def save_report(path, report):
    temporary = path.with_suffix(".json.part")
    temporary.write_text(json.dumps(report, indent=2) + "\n")
    temporary.replace(path)


def legacy_packages(settings: Settings) -> set[str]:
    packages = set()
    for path in settings.raw_dir("speeches", "legacy-csv").glob("*.coverage.csv"):
        with path.open(encoding="utf-8-sig", newline="") as stream:
            packages.update(r["package_id"] for r in csv.DictReader(stream) if r["status"] == "ok")
    return packages


def collect_calendar_dates(settings, downloader, index, packages):
    """Fetch only opening/frontmatter documents needed to repair legacy dates."""
    folder = settings.raw_dir("speeches", "govinfo-dates")
    maps, errors = {}, {}
    for package in sorted(packages):
        try:
            path = index / f"{package}.mods.xml"
            downloader.fetch(f"https://www.govinfo.gov/metadata/pkg/{package}/mods.xml", path)
            xml = path.read_text()
            html = {}
            candidates = date_candidates(xml, package)
            for granules in candidates.values():
                for granule in granules:
                    path = folder / f"{package}__{granule}.htm"
                    downloader.fetch(
                        f"https://www.govinfo.gov/content/pkg/{package}/html/{granule}.htm", path
                    )
                    html[granule] = path.read_text()
            pdf_text = {}
            for book, granules in candidates.items():
                if any(printed_calendar_date(html[gid]) for gid in granules):
                    continue
                for granule in granules:
                    path = folder / f"{package}__{granule}.pdf"
                    try:
                        downloader.fetch(
                            f"https://www.govinfo.gov/content/pkg/{package}/pdf/{granule}.pdf", path
                        )
                    except NotFound:
                        continue
                    reader = PdfReader(path)
                    if reader.pages and printed_date_from_text(
                        text := reader.pages[0].extract_text()
                    ):
                        pdf_text[book] = text
                        break
            maps[package] = calendar_dates(xml, package, html, pdf_text)
        except (NotFound, DownloadError, ValueError, KeyError, PyPdfError) as exc:
            errors[package] = str(exc)
            log.error("Calendar-date verification for %s: %s", package, exc)
    return maps, errors


def collect(
    settings: Settings,
    start: str | None = None,
    end: str | None = None,
    *,
    downloader: Downloader | None = None,
) -> dict:
    start = start or settings.scope_start
    today = datetime.now(ZoneInfo("America/Detroit")).date()
    end = end or today.isoformat()
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last or last > today:
        raise ValueError("Speech range must be ordered and cannot end in the future")
    own = downloader is None
    downloader = downloader or Downloader(settings.user_agent, settings.delay_seconds, timeout=180)
    index = settings.raw_dir("speeches", "govinfo-index")
    folder = settings.raw_dir("speeches", "govinfo-zip")
    folder.mkdir(parents=True, exist_ok=True)
    report = {
        "start": start,
        "end": end,
        "collected_at": utc_now(),
        "packages": [],
        "discovery_complete": False,
        "complete": False,
    }
    report_path = folder / "collection.json"
    try:
        packages = set()
        revision = today.isoformat()
        # Include adjacent editions: their later books may cover the range's first day.
        discovery_first = first - timedelta(days=7)
        for year in range(discovery_first.year, last.year + 1):
            path = index / f"CREC_{year}_sitemap_{revision}.xml"
            downloader.fetch(f"https://www.govinfo.gov/sitemap/CREC_{year}_sitemap.xml", path)
            discovered = sitemap_packages(path.read_text())
            if not discovered:
                raise DownloadError(f"Empty package discovery: {path}")
            packages.update(discovered)
        imported = legacy_packages(settings)
        packages.update(imported)
        covered_days = {}
        archive = index / f"senate-floor-archive_{revision}.htm"
        downloader.fetch(ARCHIVE_URL, archive)
        # Senate's archive starts in 2014; sitemaps supply 2013 and all issue suffixes.
        archive_days = archive_dates(archive.read_text())
        if not archive_days:
            raise DownloadError(f"No Record links in Senate archive: {archive}")
        # Opening-Congress Jan 3 volume packages can be missing from the sitemap.
        for year in range(first.year, last.year + 1):
            day = f"{year}-01-03"
            if not start <= day <= end:
                continue
            if any(p.startswith(f"CREC-{day}") for p in packages):
                continue
            for volume in (year - 1855, year - 1854):
                package = f"CREC-{day}-v{volume}"
                path = index / f"{package}.mods.xml"
                try:
                    downloader.fetch(
                        f"https://www.govinfo.gov/metadata/pkg/{package}/mods.xml", path
                    )
                    metadata_articles(path.read_text(), package)
                except (NotFound, ValueError):
                    continue
                packages.add(package)
        corrections, calendar_errors = collect_calendar_dates(
            settings, downloader, index, multibook_packages(settings)
        )
        report["legacy_calendar_dates"] = corrections
        report["legacy_calendar_errors"] = calendar_errors
        for package, books in corrections.items():
            for day in books.values():
                covered_days.setdefault(day, set()).add(package)
        for day in archive_days:
            if not any(p.startswith(f"CREC-{day}") for p in packages):
                if day in covered_days:
                    continue
                packages.add(f"CREC-{day}")
        report["archive_dates_in_multibook_packages"] = {
            day: sorted(covered_days[day])
            for day in sorted(covered_days)
            if day in archive_days and not any(p.startswith(f"CREC-{day}") for p in packages)
        }
        selected = sorted(
            p for p in packages if discovery_first.isoformat() <= package_date(p) <= end
        )
        report["expected_packages"] = len(selected)
        report["discovery_complete"] = True
        save_report(report_path, report)
        log.info(
            "%d issue packages in range; %d covered by legacy snapshot",
            len(selected),
            len(set(selected) & imported),
        )
        for i, package in enumerate(selected, 1):
            entry = {"package_id": package, "date": package_date(package)}
            if package in imported:
                entry["status"] = "legacy-csv"
            else:
                path = folder / f"{package}.zip"
                try:
                    # House-only sitting dates need metadata, not an entire issue ZIP.
                    # Verify absence of Senate articles rather than trusting the archive alone.
                    day = package_date(package)
                    if not path.exists() and (day < "2014-01-01" or day not in archive_days):
                        mods = index / f"{package}.mods.xml"
                        downloader.fetch(
                            f"https://www.govinfo.gov/metadata/pkg/{package}/mods.xml", mods
                        )
                        articles = metadata_articles(mods.read_text(), package)
                        if not articles:
                            entry.update(status="no-senate", senate_articles=0)
                            report["packages"].append(entry)
                            continue
                    downloader.fetch(f"https://www.govinfo.gov/content/pkg/{package}.zip", path)
                    with ZipFile(path) as zipped:
                        articles = zip_articles(zipped, package)
                        turn_count = sum(1 for _ in zip_turns(zipped, package))
                    entry.update(
                        status="ok", senate_articles=len(articles), speech_turns=turn_count
                    )
                except (
                    NotFound,
                    DownloadError,
                    BadZipFile,
                    KeyError,
                    ValueError,
                    PyPdfError,
                ) as exc:
                    entry.update(status="error", error=str(exc))
                    log.error("%s: %s", package, exc)
                    if isinstance(exc, DownloadError) and any(
                        status in str(exc) for status in ("HTTP 403", "HTTP 429")
                    ):
                        report["packages"].append(entry)
                        report["fatal_error"] = str(exc)
                        raise
            report["packages"].append(entry)
            if i % 25 == 0 or entry["status"] == "error":
                log.info("Checked %d/%d packages", i, len(selected))
                save_report(report_path, report)
        report["complete"] = not calendar_errors and all(
            p["status"] != "error" for p in report["packages"]
        )
    finally:
        save_report(report_path, report)
        if own:
            downloader.close()
    if not report["complete"]:
        raise DownloadError(f"Incomplete speech collection; inspect {report_path}")
    return report
