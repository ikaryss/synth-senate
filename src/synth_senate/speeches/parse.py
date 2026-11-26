"""Pure adapters around the original Senate Record parser (segmentation v1)."""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from dataclasses import replace
from datetime import date, timedelta
from io import BytesIO
from zipfile import ZipFile

from pypdf import PdfReader

from synth_senate.speeches.record import (
    NS,
    PAGE_MARKER,
    Article,
    parse_metadata,
    parse_speeches,
    record_text,
)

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
CLOCK = r"(?:\d{1,2}(?::\d{2})?\s*(?:a\.m\.|p\.m\.|noon|midnight)|noon|midnight)"
OPENING_CLOCK = re.compile(
    rf"\bThe Senate (?:met|assembled|reassembled)\s+at\s+({CLOCK})", re.IGNORECASE
)
CLOSING_CLOCK = re.compile(
    rf"\bthe Senate,?\s*(?:\(\s*at\s+({CLOCK})([^)]*)\)|at\s+({CLOCK}))"
    r"\s*,?\s*(?:adjourned|recessed)\b",
    re.IGNORECASE,
)
ROLLCALL = re.compile(
    r"^[ \t]*\[Roll\s*call Vote No\.\s*(\d+)\s+(?:Leg|Ex)\.\s*\][ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
VoteDates = Mapping[tuple[int, int, int], str]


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


def clock_minutes(value: str) -> int:
    """Convert a printed Senate clock to minutes after midnight."""
    value = re.sub(r"\s+", "", value.lower())
    if "midnight" in value:
        return 0
    if "noon" in value:
        return 12 * 60
    match = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?([ap])\.m\.", value)
    if not match:
        raise ValueError(f"Invalid Senate clock: {value}")
    hour, minute = int(match[1]), int(match[2] or 0)
    if not 1 <= hour <= 12 or not 0 <= minute < 60:
        raise ValueError(f"Invalid Senate clock: {value}")
    return (hour % 12 + (12 if match[3] == "p" else 0)) * 60 + minute


def recorded_vote_dates(printed_day: str, text: str, vote_dates: VoteDates) -> list[str]:
    """Match structural tally headers to official dates, excluding reproduced past votes."""
    opened = date.fromisoformat(printed_day)
    congress = (opened.year - 1789) // 2 + 1
    session = 1 if opened.year % 2 else 2
    upper_day = (opened + timedelta(days=2)).isoformat()
    dates = []
    for match in ROLLCALL.finditer(text):
        key = (congress, session, int(match[1]))
        exact = vote_dates.get(key)
        if exact is not None and printed_day <= exact <= upper_day:
            dates.append(exact)
            continue
        # January 1/2 may still belong to the preceding Congress/session.
        nearby = {
            day
            for (_, _, number), day in vote_dates.items()
            if number == int(match[1]) and printed_day <= day <= upper_day
        }
        if len(nearby) > 1:
            raise ValueError(f"Ambiguous printed roll-call date: {key}/{sorted(nearby)}")
        if nearby:
            dates.append(nearby.pop())
            continue
        if key not in vote_dates:
            raise ValueError(f"Printed roll call has no official vote date: {key}")
        voted = vote_dates[key]
        if voted < printed_day:
            continue
        raise ValueError(f"Printed roll call falls outside Senate sitting: {key}/{voted}")
    return dates


def floor_tally_dates(printed_day: str, text: str, vote_dates: VoteDates) -> list[str]:
    """Use only procedural result blocks as proof that earlier articles predate a vote."""
    dates = []
    for match in ROLLCALL.finditer(text):
        before = text[max(0, match.start() - 350) : match.start()]
        after = text[match.end() : match.end() + 250]
        if not re.search(r"^  The result was announced[^:]*:\s*\Z", before, re.MULTILINE):
            continue
        if not re.search(
            r"^[ \t]*(?:YEAS|NAYS|GUILTY|NOT GUILTY)(?:--|[—–])\d+", after, re.MULTILINE
        ):
            continue
        dates.extend(recorded_vote_dates(printed_day, match[0], vote_dates))
    return dates


def is_vote_announcement(text: str, category: str, source_text: str) -> bool:
    """Recognize a pure absence notice alongside an actual procedural vote tally.

    Whips repeat these spoken notices at successive votes. Their equality is
    intentional repetition, not a duplicated source article. Only the precise
    notice grammar and a live result block establish this classification;
    ordinary debate and announcements quoted in documents remain unclassified.
    ``source_text`` is the plain rendition returned by ``record_text``.
    """
    if category not in {"SCLOTURE", "SEXECCAL", "SEXECSESSION"}:
        return False
    paragraphs = [" ".join(part.split()) for part in text.strip().split("\n\n")]
    if not 1 <= len(paragraphs) <= 2:
        return False
    person = (
        r"the Senator from [A-Z][a-z]+(?: [A-Z][a-z]+)* "
        r"\((?:Mr|Mrs|Ms|Miss|Dr)\. [A-Z][A-Za-z.'’\-]*(?: [A-Z][A-Za-z.'’\-]*)*\)"
    )
    people = person + rf"(?:(?:,\s*|,?\s+and\s+){person})*"
    notice = (
        rf"(?:The following Senators are necessarily absent:\s*{people}\."
        rf"|I announce that\s+{people},?\s+(?:is|are) necessarily absent\.)"
    )
    if not re.fullmatch(notice, paragraphs[0]):
        return False
    if len(paragraphs) == 2:
        vote = r"(?:``(?:yea|nay|yes|no)\.?''|[\"“](?:yea|nay|yes|no)\.?[\"”])"
        intention = rf"{person} would have (?:voted|noted) {vote}"
        further = rf"Further, if present and voting, {intention}(?: and {intention})*\.?"
        if not re.fullmatch(further, paragraphs[1]):
            return False
    for match in ROLLCALL.finditer(source_text):
        before = "\n".join(
            line
            for line in source_text[max(0, match.start() - 500) : match.start()].splitlines()
            if not PAGE_MARKER.fullmatch(line.strip())
        )
        if not re.search(
            r"^  (?:The result was announced|The yeas and nays resulted)[^:]*:\s*\Z",
            before,
            re.MULTILINE,
        ):
            continue
        after = [
            line.strip()
            for line in source_text[match.end() :].splitlines()
            if line.strip() and not PAGE_MARKER.fullmatch(line.strip())
        ]
        if after and re.fullmatch(r"(?:YEAS|NAYS)(?:--|[—–])\d+", after[0]):
            return True
    return False


def sitting_end_date(
    printed_day: str,
    article_texts: Iterable[str],
    *,
    vote_dates: VoteDates | None = None,
) -> str:
    """Date a book at the latest calendar day established by its sitting.

    Only structural evidence establishes a later day: an adjournment's explicit
    date, a closing clock earlier than the opening clock, or a printed roll-call
    header matched to the official Senate roll-call table. Mentions of dates in
    speeches, insertion material and the *next* convening date are not evidence.
    All turns in the book receive this conservative end date because the Record
    generally provides no reliable per-turn midnight boundary.
    """
    opened = date.fromisoformat(printed_day)
    texts = list(article_texts)
    latest = opened
    opening_clocks = [
        clock_minutes(match[1]) for text in texts for match in OPENING_CLOCK.finditer(text)
    ]
    for text in texts:
        for closing in CLOSING_CLOCK.finditer(text):
            if opening_clocks and clock_minutes(closing[1] or closing[3]) < opening_clocks[0]:
                latest = max(latest, opened + timedelta(days=1))
            # Restrict calendar-date evidence to the parenthesized closing
            # narrative. The following "until ..." names a future sitting.
            context = closing[2] or ""
            for match in re.finditer(CALENDAR_DATE, context, re.IGNORECASE):
                weekday, month, day, year = match.groups()
                if month.upper() not in MONTHS:
                    raise ValueError(f"Invalid adjournment month: {month}")
                ended = date(int(year), MONTHS[month.upper()], int(day))
                if WEEKDAYS[ended.weekday()] != weekday.upper() or ended < opened:
                    raise ValueError(f"Invalid adjournment date: {match[0]}")
                latest = max(latest, ended)
        if vote_dates:
            for day in recorded_vote_dates(printed_day, text, vote_dates):
                latest = max(latest, date.fromisoformat(day))
    return latest.isoformat()


def conservative_dates(
    xml: str,
    package: str,
    html_by_granule: dict[str, str],
    pdf_text_by_book: dict[str, str] | None = None,
    vote_dates: VoteDates | None = None,
) -> dict[str, str]:
    """Combine printed book dates and the sitting's published end-date evidence."""
    printed = calendar_dates(xml, package, html_by_granule, pdf_text_by_book)
    texts: dict[str, list[tuple[str, str]]] = {book: [] for book in printed}
    for granule, html in html_by_granule.items():
        book = book_key(granule)
        if book in texts:
            texts[book].append((granule, record_text(html)))
    result = {
        book: sitting_end_date(
            day,
            (text for _, text in sorted(texts[book], key=lambda pair: page_order(pair[0]))),
            vote_dates=vote_dates,
        )
        for book, day in printed.items()
    }
    # A ZIP's book boundary is a printing boundary, not proof that the Senate
    # stopped before midnight. Share end-date evidence across books until an
    # adjournment followed by a new opening proves a separate sitting. Books
    # printed on the same date remain conservative even with separate openings.
    parent = {book: book for book in printed}

    def representative(book: str) -> str:
        while parent[book] != book:
            book = parent[book]
        return book

    def join(first: str, second: str) -> None:
        parent[representative(second)] = representative(first)

    books = sorted(printed, key=lambda book: int(book[2:]) if book.startswith("pt") else 0)
    for index, book in enumerate(books):
        for previous in books[:index]:
            if printed[previous] == printed[book]:
                join(previous, book)
        if index:
            previous = books[index - 1]
            previous_adjourned = any(
                "adjourned" in match[0].lower()
                for _, text in texts[previous]
                for match in CLOSING_CLOCK.finditer(text)
            )
            newly_opened = any(OPENING_CLOCK.search(text) for _, text in texts[book])
            if not (previous_adjourned and newly_opened):
                join(previous, book)
    latest: dict[str, str] = {}
    for book, day in result.items():
        group = representative(book)
        latest[group] = max(latest.get(group, day), day)
    return {book: latest[representative(book)] for book in books}


def page_order(granule: str) -> tuple[float, int]:
    """Printed page order, independent of the order of MODS constituents."""
    match = re.search(r"-PgS(\d+)(?:-(\d+))?$", granule)
    return (int(match[1]), int(match[2] or 0)) if match else (float("inf"), 0)


def article_page_spans(xml: str) -> dict[str, tuple[int, int]]:
    """Read the printed Senate page extents published in issue MODS."""
    spans = {}
    for item in ET.fromstring(xml).findall("m:relatedItem[@type='constituent']", NS):
        gid = item.findtext("m:extension/m:accessId", default="", namespaces=NS)
        start = item.findtext("m:part/m:extent/m:start", default="", namespaces=NS)
        end = item.findtext("m:part/m:extent/m:end", default="", namespaces=NS)
        if re.fullmatch(r"S\d+", start) and re.fullmatch(r"S\d+", end):
            spans[gid] = (int(start[1:]), int(end[1:]))
    return spans


def primary_articles(xml: str, articles: Iterable[Article]) -> list[Article]:
    """Keep the umbrella statement, omitting its MODS-designated bill copies.

    GovInfo publishes an SSTATEMENTS article and SSTATEMENTSIND articles on the
    same printed pages. Individual copies are omitted only when a same-book
    umbrella encloses their entire MODS page span. An orphan individual article
    remains eligible, so missing umbrellas cannot silently remove statements.
    """
    spans = article_page_spans(xml)
    articles = list(articles)
    umbrellas = [a for a in articles if a.category == "SSTATEMENTS" and a.granule_id in spans]
    result = []
    for article in articles:
        span = spans.get(article.granule_id)
        duplicate = (
            article.category == "SSTATEMENTSIND"
            and span
            and any(
                book_key(umbrella.granule_id) == book_key(article.granule_id)
                and spans[umbrella.granule_id][0] <= span[0]
                and span[1] <= spans[umbrella.granule_id][1]
                for umbrella in umbrellas
            )
        )
        if not duplicate:
            result.append(article)
    return result


def source_articles(
    xml: str,
    package: str,
    html_by_granule: dict[str, str],
    pdf_text_by_book: dict[str, str] | None = None,
    vote_dates: VoteDates | None = None,
) -> list[Article]:
    """Select unique Senate content and assign conservative dates from raw sources."""
    articles = primary_articles(xml, metadata_articles(xml, package))
    days = conservative_dates(xml, package, html_by_granule, pdf_text_by_book, vote_dates)
    bounds: list[tuple[int, str]] = []
    spans = article_page_spans(xml)
    if vote_dates:
        printed = calendar_dates(xml, package, html_by_granule, pdf_text_by_book)
        for article in articles:
            submitted = article.category.startswith(
                ("SADDITIONAL", "SSTATEMENTS", "STEXT", "SSUBMITTED")
            )
            if article.granule_id in spans and not submitted:
                for day in floor_tally_dates(
                    printed[book_key(article.granule_id)],
                    record_text(html_by_granule[article.granule_id]),
                    vote_dates,
                ):
                    bounds.append((spans[article.granule_id][0], day))
    result = []
    for article in articles:
        day = days[book_key(article.granule_id)]
        span = spans.get(article.granule_id)
        if span:
            # A completed article ending strictly before a later tally's first
            # printed page is known to precede that officially dated vote.
            # Overlapping pages and turns inside the tally article stay at the
            # conservative sitting end date; no per-turn timestamps are guessed.
            earlier = [bound for page, bound in bounds if span[1] < page]
            if earlier:
                day = min(day, min(earlier))
        result.append(replace(article, date=day))
    return result


def article_turns(html: str, article: Article):
    """Yield original named-turn order, retaining unresolved speaker identities."""
    attributed, unresolved = parse_speeches(html, article)
    yield from sorted(attributed + unresolved, key=lambda row: row["turn_index"])


def book_signature(
    xml: str,
    package: str,
    book: str,
    html_by_granule: Mapping[str, str],
    *,
    dates_by_granule: Mapping[str, str] | None = None,
) -> tuple:
    """Identify a complete published Senate book across repackaged issue aliases.

    Match every non-frontmatter article, including metadata-filtered individual
    statements. Only the generated first bracketed Record header is omitted
    from rendered text; printed headings, page markers and whitespace stay.
    Book labels may change when an individual issue is bundled into a package.
    """
    items = []
    for article in metadata_articles(xml, package):
        if book_key(article.granule_id) != book:
            continue
        text = record_text(html_by_granule[article.granule_id])
        lines = text.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if not line.strip():
                continue
            if re.fullmatch(r"\[Congressional Record Volume[^\n]*\]\n?", line):
                del lines[index]
            break
        members = tuple(
            (member.label, member.name, member.bioguide_id, member.state, member.party)
            for member in article.members
        )
        items.append(
            (
                article.granule_id.split(f"-{book}-", 1)[1],
                article.date,
                dates_by_granule.get(article.granule_id) if dates_by_granule is not None else None,
                article.title,
                article.category,
                members,
                hashlib.sha256("".join(lines).encode("utf-8")).hexdigest(),
            )
        )
    if not items:
        raise ValueError(f"No Senate articles in {package}/{book}")
    return package_date(package), tuple(sorted(items))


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


def zip_articles(archive: ZipFile, package: str, vote_dates: VoteDates | None = None):
    """Select unique Senate articles from the package's authoritative MODS."""
    xml = archive.read(f"{package}/mods.xml").decode("utf-8-sig")
    articles = metadata_articles(xml, package)
    candidates = date_candidates(xml, package)
    granules = {article.granule_id for article in articles}
    granules.update(granule for entries in candidates.values() for granule in entries)
    html = {
        granule: archive.read(f"{package}/html/{granule}.htm").decode("utf-8-sig")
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
    return source_articles(xml, package, html, pdf_text, vote_dates)


def zip_turns(archive: ZipFile, package: str, vote_dates: VoteDates | None = None):
    """Yield original-parser rows without extracting or repacking source files."""
    for article in sorted(zip_articles(archive, package, vote_dates), key=lambda a: a.granule_id):
        html = archive.read(f"{package}/html/{article.granule_id}.htm").decode("utf-8-sig")
        yield from article_turns(html, article)
