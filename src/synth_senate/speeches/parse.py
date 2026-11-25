"""Pure adapters around the original Senate Record parser (segmentation v1)."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import replace
from datetime import date
from io import BytesIO
from zipfile import ZipFile

from pypdf import PdfReader

from synth_senate.speeches.record import NS, parse_metadata, parse_speeches, record_text

PACKAGE_RE = re.compile(r"CREC-(\d{4}-\d{2}-\d{2})(?:-[vi]\d+)*\Z")
MONTHS = {
    name.upper(): index
    for index, name in enumerate(
        [
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ],
        1,
    )
}
WEEKDAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
CALENDAR_DATE = rf"({'|'.join(WEEKDAYS)}),?[ \t\n]+([A-Z]+)[ \t\n]+(\d{{1,2}}),[ \t\n]+(\d{{4}})"
PRINTED_DATES = [
    # The masthead is printed on the page. Bracketed rendition headers use the
    # legislative package date and are deliberately excluded.
    re.compile(
        rf"^[ \t]*Vol\.[ \t]*\d+\s+WASHINGTON,[ \t]*{CALENDAR_DATE}"
        rf"\s*No\.[ \t]*\d+(?:[ \t]*(?:--|[—–])[ \t]*(?:Part|Book)[ \t]+[IVXLCDM]+)?[ \t]*$",
        re.IGNORECASE | re.MULTILINE,
    ),
    # On later books the Senate heading, rather than the package masthead, gives
    # the calendar date. A legislative-day parenthesis does not match this form.
    re.compile(
        rf"^[ \t]*SENATE[ \t\n]*(?:[—–-]+[ \t]*)?{CALENDAR_DATE}[ \t]*(?=\n|$)",
        re.IGNORECASE | re.MULTILINE,
    ),
]
DATE_CONTEXT_END = re.compile(
    r"^\s*(?:The Senate (?:met|assembled)\b|"
    r"(?:Mr|Mrs|Ms|Miss|Dr)\.\s+(?:Mc)?[A-Z][A-Z'’ -]*\.|"
    r"The (?:VICE PRESIDENT|PRESIDING OFFICER)\.)",
    re.MULTILINE,
)


def book_key(granule: str) -> str:
    match = re.search(r"-(pt\d+|txt)-PgS", granule)
    if not match:
        raise ValueError(f"Invalid Senate book identifier: {granule}")
    return match[1]


def printed_calendar_date(html: str) -> str | None:
    """Read the printed Senate date, ignoring the generated legislative-date header."""
    return printed_date_from_text(record_text(html))


def printed_date_from_text(text: str) -> str | None:
    """Read a printed masthead/heading from Senate HTML text or an opening PDF page.

    A book's printed calendar date is the session date recorded on that page.
    It does not establish when an individual turn occurred during an overnight
    sitting. Never advance dates from mentions of midnight or a legislative day.
    """
    # Date evidence must precede the opening narrative or dialogue. Printed
    # mastheads reproduced in a senator's quotation cannot date the book.
    if boundary := DATE_CONTEXT_END.search(text):
        text = text[: boundary.start()]
    days = set()
    for pattern in PRINTED_DATES:
        for match in pattern.finditer(text):
            weekday, month, day, year = match.groups()
            if month.upper() not in MONTHS:
                raise ValueError(f"Invalid printed month: {month}")
            parsed = date(int(year), MONTHS[month.upper()], int(day))
            if WEEKDAYS[parsed.weekday()] != weekday.upper():
                raise ValueError(f"Printed date has inconsistent weekday: {match[0].strip()}")
            days.add(parsed.isoformat())
    if len(days) > 1:
        raise ValueError(f"Conflicting printed Senate dates: {sorted(days)}")
    return next(iter(days), None)


def date_candidates(xml: str, package: str) -> dict[str, list[str]]:
    """Return each book's front matter and earliest Senate article.

    MODS constituents are not reliably in page order (2013-03-19 starts with
    nominations from the end of the book), so use the printed page identifier.
    Explicit opening classifications/titles also cover older PgSnull identifiers.
    """
    metadata_articles(xml, package)
    books = {}
    for item in ET.fromstring(xml).findall("m:relatedItem[@type='constituent']", NS):
        if item.findtext("m:extension/m:granuleClass", namespaces=NS) != "SENATE":
            continue
        granule = item.findtext("m:extension/m:accessId", namespaces=NS) or ""
        book = book_key(granule)
        category = item.findtext("m:extension/m:subGranuleClass", namespaces=NS)
        title = item.findtext("m:titleInfo/m:title", default="", namespaces=NS).strip().upper()
        books.setdefault(book, []).append((granule, category, title))
    candidates = {}
    for book, entries in books.items():
        fronts = [gid for gid, category, _ in entries if category == "FRONTMATTER"]
        articles = [
            (gid, category, title) for gid, category, title in entries if category != "FRONTMATTER"
        ]
        openings = [
            gid
            for gid, category, title in articles
            if category == "CALLTOORDER" or title in {"SENATE", "CONGRESSIONAL RECORD"}
        ]
        if articles:

            def page_order(entry):
                match = re.search(r"-PgS(\d+)(?:-(\d+))?$", entry[0])
                return (int(match[1]), int(match[2] or 0)) if match else (float("inf"), 0)

            openings.append(min(articles, key=page_order)[0])
        candidates[book] = list(dict.fromkeys(fronts + openings))
    return candidates


def calendar_dates(
    xml: str,
    package: str,
    html_by_granule: dict[str, str],
    pdf_text_by_book: dict[str, str] | None = None,
) -> dict[str, str]:
    """Require explicit printed dates for every Senate book; never infer offsets.

    Only when HTML cannot supply a full printed date, accept the unchanged
    opening PDF's first-page text (e.g. truncated HTML year on 2013-04-08).
    """
    result = {}
    for book, granules in date_candidates(xml, package).items():
        found = {
            day
            for granule in granules
            if (day := printed_calendar_date(html_by_granule[granule])) is not None
        }
        if not found and pdf_text_by_book and book in pdf_text_by_book:
            if day := printed_date_from_text(pdf_text_by_book[book]):
                found.add(day)
        if len(found) != 1:
            raise ValueError(f"Missing or conflicting printed date for {package}/{book}: {found}")
        day = found.pop()
        if day < package_date(package):
            raise ValueError(f"Printed date precedes package: {package}/{book}/{day}")
        result[book] = day
    return result


def package_date(package: str) -> str:
    match = PACKAGE_RE.fullmatch(package)
    if not match:
        raise ValueError(f"Invalid Record package ID: {package}")
    return match[1]


def table_row(row: dict, canonical_ids: set[str], retrieved_at: str) -> dict:
    """Use published Bioguide IDs only; unknown identities remain real nulls."""
    package = row["package_id"]
    granule = row["granule_id"]
    turn = int(row["turn_index"])
    issue_day = package_date(package)
    day = row["date"]
    if date.fromisoformat(day).isoformat() != day or day < issue_day:
        raise ValueError(f"Invalid article date: {day} in {package}")
    if not granule.startswith(f"CREC-{issue_day}-") or turn < 1:
        raise ValueError(f"Inconsistent turn identity: {package}/{granule}/{turn}")
    bioguide = row.get("bioguide_id")
    return {
        "speech_id": f"{package}:{granule}:{turn}",
        "bioguide_id": bioguide if bioguide in canonical_ids else None,
        "speech_date": day,
        "title": row.get("title") or None,
        "text": row["speech"],
        "mentioned_measure_ids": None,
        "_retrieved_at": retrieved_at,
    }


def metadata_articles(xml: str, package: str):
    """Require an authoritative issue date; never substitute retrieval time."""
    articles = parse_metadata(xml, package_date(package), package)
    root = ET.fromstring(xml)
    issued = root.findtext("m:originInfo/m:dateIssued", namespaces=NS)
    if issued != package_date(package):
        raise ValueError(f"Missing or inconsistent MODS issue date: {package}")
    days = {
        item.findtext("m:extension/m:accessId", namespaces=NS): item.findtext(
            "m:extension/m:granuleDate", namespaces=NS
        )
        for item in root.findall("m:relatedItem[@type='constituent']", NS)
    }
    result = []
    for article in articles:
        day = days.get(article.granule_id)
        if not day or date.fromisoformat(day).isoformat() != day or day < issued:
            raise ValueError(f"Invalid or missing article date: {article.granule_id}")
        result.append(replace(article, date=day))
    return result


def zip_articles(archive: ZipFile, package: str):
    """Select unique Senate articles from the package's authoritative MODS."""
    xml = archive.read(f"{package}/mods.xml").decode("utf-8-sig")
    articles = metadata_articles(xml, package)
    candidates = date_candidates(xml, package)
    html = {
        granule: archive.read(f"{package}/html/{granule}.htm").decode("utf-8-sig")
        for granules in candidates.values()
        for granule in granules
    }
    pdf_text = {}
    for book, granules in candidates.items():
        if any(printed_calendar_date(html[gid]) for gid in granules):
            continue
        for granule in granules:
            name = f"{package}/pdf/{granule}.pdf"
            if name not in archive.namelist():
                continue
            reader = PdfReader(BytesIO(archive.read(name)))
            if reader.pages:
                text = reader.pages[0].extract_text()
                if printed_date_from_text(text):
                    pdf_text[book] = text
                    break
    days = calendar_dates(xml, package, html, pdf_text)
    return [replace(article, date=days[book_key(article.granule_id)]) for article in articles]


def zip_turns(archive: ZipFile, package: str):
    """Yield original-parser rows without extracting or repacking source files."""
    for article in sorted(zip_articles(archive, package), key=lambda a: a.granule_id):
        html = archive.read(f"{package}/html/{article.granule_id}.htm").decode("utf-8-sig")
        attributed, unresolved = parse_speeches(html, article)
        yield from sorted(attributed + unresolved, key=lambda r: r["turn_index"])
