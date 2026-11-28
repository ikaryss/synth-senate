"""Pure parsers for Senate archive HTML, GovInfo MODS, and Record articles."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from html.parser import HTMLParser

NS = {"m": "http://www.loc.gov/mods/v3"}


@dataclass(frozen=True)
class Member:
    label: str
    name: str
    bioguide_id: str
    state: str
    party: str


@dataclass(frozen=True)
class Article:
    date: str
    granule_id: str
    title: str
    category: str
    url: str
    members: tuple[Member, ...]
    package_id: str = ""


def archive_dates(html: str) -> list[str]:
    """The archive's actual Congressional Record links identify session dates."""
    return sorted(set(re.findall(r'CREC-(\d{4}-\d{2}-\d{2})(?=[/".\-])', html)))


def sitemap_packages(xml: str) -> list[str]:
    """Preserve volume/issue suffixes for days with multiple Record packages."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError("Invalid XML in GovInfo sitemap") from exc
    if root.tag != "{http://www.sitemaps.org/schemas/sitemap/0.9}urlset":
        raise ValueError("Expected a GovInfo sitemap urlset")
    return sorted(set(re.findall(r"/app/details/(CREC-\d{4}-\d{2}-\d{2}(?:-[vi]\d+)*)<", xml)))


def parse_metadata(xml: str, date: str, package_id: str = "") -> list[Article]:
    package_id = package_id or f"CREC-{date}"
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError("Invalid XML in GovInfo issue metadata") from exc
    if root.tag != f"{{{NS['m']}}}mods":
        raise ValueError("Expected GovInfo MODS metadata, not an error page")
    issued = root.findtext("m:originInfo/m:dateIssued", namespaces=NS)
    if issued and issued != date:
        raise ValueError(f"Metadata date {issued} does not match {date}")
    articles = []
    seen = set()
    for item in root.findall("m:relatedItem[@type='constituent']", NS):
        if item.findtext("m:extension/m:granuleClass", namespaces=NS) != "SENATE":
            continue
        if item.findtext("m:extension/m:subGranuleClass", namespaces=NS) == "FRONTMATTER":
            continue
        granule = item.findtext("m:extension/m:accessId", namespaces=NS) or ""
        if not re.fullmatch(rf"CREC-{re.escape(date)}-(?:pt\d+|txt)-PgS[\w-]*", granule):
            raise ValueError(f"Unexpected Senate granule ID: {granule}")
        if granule in seen:
            continue
        seen.add(granule)
        members = []
        for person in item.findall("m:extension/m:congMember", NS):
            if person.get("chamber") != "S" or person.get("role", "").upper() != "SPEAKING":
                continue
            names = {n.get("type"): n.text or "" for n in person.findall("m:name", NS)}
            label = names.get("parsed", "").strip()
            bioguide = person.get("bioGuideId", "")
            if label and bioguide:
                members.append(
                    Member(
                        label,
                        " ".join(names.get("authority-fnf", "").split()),
                        bioguide,
                        person.get("state", ""),
                        person.get("party", ""),
                    )
                )
        # The actual rendition URL handles special volume/issue package names.
        url = next(
            (
                u.text
                for u in item.findall("m:location/m:url", NS)
                if u.get("displayLabel") == "HTML rendition" and u.text
            ),
            f"https://www.govinfo.gov/content/pkg/{package_id}/html/{granule}.htm",
        )
        articles.append(
            Article(
                date,
                granule,
                item.findtext("m:titleInfo/m:title", default="", namespaces=NS),
                item.findtext("m:extension/m:subGranuleClass", default="", namespaces=NS),
                url,
                tuple(members),
                package_id,
            )
        )
    return articles


class PreformattedText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.depth = 0
        self.found = False

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "pre":
            self.depth += 1
            self.found = True
        elif tag == "br" and self.depth:
            self.parts.append("\n")
        elif tag == "bullet" and self.depth:
            self.parts.append("\x01")

    def handle_endtag(self, tag: str) -> None:
        if tag == "pre":
            self.depth = max(0, self.depth - 1)

    def handle_data(self, data: str) -> None:
        if self.depth:
            self.parts.append(data)


def record_text(html: str) -> str:
    parser = PreformattedText()
    parser.feed(html)
    text = "".join(parser.parts).replace("\r\n", "\n").replace("\r", "\n")
    if not parser.found or "[Congressional Record" not in text or "[Senate]" not in text:
        raise ValueError("Expected a Senate Congressional Record <pre> transcript")
    # Some GovInfo issues shift the entire printed body five columns right
    # (2022-12-21 is one), while leaving the generated rendition header at zero.
    # Padded blank lines distinguish that mechanical margin from an indented
    # document. Remove only the common body margin; accepting arbitrary speaker
    # indentation would turn names inside quoted documents into floor turns.
    header = re.search(r"^From the Congressional Record Online[^\n]*(?:\n|$)", text, re.MULTILINE)
    if header:
        body = text[header.end() :]
        lines = body.splitlines(keepends=True)
        indents = [len(line) - len(line.lstrip(" ")) for line in lines if line.strip()]
        padded_blank = any(line.rstrip("\n") == "     " for line in lines)
        if indents and min(indents) == 5 and padded_blank:
            body = "".join(line[5:] if line.startswith("     ") else line for line in lines)
            text = text[: header.end()] + body
    return text


def normalized_label(label: str) -> str:
    label = re.sub(r"^(?:Mr|Mrs|Ms|Miss|Dr)\.\s+", "", label.strip())
    return " ".join(label.replace("’", "'").upper().rstrip(".").split())


def resolve_member(label: str, members: tuple[Member, ...]) -> Member | None:
    """Resolve within the article's dated metadata; refuse ambiguous surnames."""
    key = normalized_label(label)
    exact = {m.bioguide_id: m for m in members if normalized_label(m.label) == key}
    if len(exact) == 1:
        return next(iter(exact.values()))
    # A state qualifier may be omitted in one of the two representations.
    surname = re.split(r"\s+OF\s+", key, maxsplit=1)[0]
    candidates = {
        m.bioguide_id: m
        for m in members
        if re.split(r"\s+OF\s+", normalized_label(m.label), maxsplit=1)[0] == surname
    }
    if len(candidates) == 1 and " OF " not in key:
        return next(iter(candidates.values()))
    return None


# These labels begin printed paragraphs, not references to senators in prose.
# Match printed paragraph indentation (or submitted-statement bullet). Deeply
# indented quoted documents cannot start turns. McCONNELL/McCAIN are mixed case.
NAMED_SPEAKER = re.compile(
    r"^(?: {1,2}|\x01 ?)(?P<label>(?:Mr|Mrs|Ms|Miss|Dr)\. "
    r"(?:Mc)?[A-ZÀ-ÖØ-Þ][A-ZÀ-ÖØ-Þ'’\-]*(?: (?:Mc)?[A-ZÀ-ÖØ-Þ][A-ZÀ-ÖØ-Þ'’\-]*)*"
    r"(?: of [A-Z][A-Za-z]*(?: [A-Z][A-Za-z]*)*)?)\.\s*(?P<text>.*)$"
)
ROLE_SPEAKER = re.compile(
    r"^  (?:The (?:[A-Z][A-Z ]*(?: pro tempore| [Dd]esignate| presiding)?)"
    r"(?: \([^)]*\)| \[presiding\])?\.|"
    r"(?:Mr|Mrs|Ms|Dr)\. (?:Manager|Counsel) [A-Z]|"
    r"(?:The|A) (?:legislative|senior assistant legislative|assistant legislative|"
    r"bill|reading|enrolling|executive|assistant executive) clerk\b)"
)
EDITORIAL = re.compile(
    r"^  (?:(?:Mr|Mrs|Ms|Dr)\. (?:Mc)?[A-Z][A-Z '\-]+ addressed the Chair\.|"
    r"There being no objection\b|Without objection, it was so ordered|So ordered\.?\s*$|"
    r"The (?:bill|resolution|amendment|motion|nomination|question|clerk|"
    r"assistant|legislative|senior assistant|executive clerk|Presiding Officer)"
    r"(?: \([^)]*\))?(?:, as amended,)? "
    r"(?:was |were |is |being |read |proceeded |called |announced |put |stated )|"
    r"The Senate (?:proceeded|resumed|adjourned|recessed)|"
    r"The result was announced|The yeas and nays|The roll was called|"
    r"The nomination was confirmed|Under the previous order,|"
    r"\((?:At |The |Mr\.|Ms\.|Mrs\.|By unanimous consent))"
)
PAGE_MARKER = re.compile(r"^\[\[Page [^]]+\]\]\s*$")
SEPARATOR = re.compile(r"^\s*_{5,}\s*$")
PROCEDURAL = re.compile(
    r"\b(?:quorum call|absence of a quorum|ask unanimous consent|yield the floor|"
    r"yield back|suggest the absence|move to (?:proceed|reconsider|table|adjourn)|"
    r"call up|ask for the (?:yeas|regular order))\b",
    re.IGNORECASE,
)
INSERTION_FORMULA = re.compile(
    r"\b(?:There being no objection,\s*)?(?:the |a )?"
    r"(?:material|article|letter|statement|table|list|text|document|report|amendment)"
    r"(?:\s+of\s+(?:the|my|this)\s+(?:bill|joint resolution|resolution|amendment|legislation))?"
    # Published renditions occasionally omit "be"/"in", print "was be", or
    # spell Record "Reord". The complete printing formula still identifies
    # inserted material; a missing colon after "as follows" is also attested.
    r"\s+(?:was|were)\s+(?:(?:ordered to(?: be)?|so|be)\s+)?"
    r"(?:printed|inserted|included)\s+(?:in\s+)?the Re(?:c)?ord\b"
    r"(?:[^:\n]*?\bas follows\b\s*:?\s*|\s*:\s*)",
    re.IGNORECASE,
)
INSERTION_REQUEST = re.compile(
    r"\b(?:I ask|I request|ask unanimous consent|request unanimous consent)\b"
    r"(?=[\s\S]*\b(?:print|printed|insert|inserted|include|included|appear|made a part)\b)"
    r"(?=[\s\S]*\bRecord\b)"
    r"(?=[\s\S]*\b(?:following|articles?|letters?|statements?|material|tables?|lists?|text|"
    r"documents?|documentation|notifications?|reports?|editorials?)\b)",
    re.IGNORECASE,
)
# Like the editorial formula, "The material follows:" introduces requested material.
MATERIAL_FOLLOWS = re.compile(
    r"^  The (?:material|text|letters?|statements?|articles?|documents?|list|reports?|"
    r"editorials?|information)\b[^.:\n]{0,60}\bfollows?:"
)
# "...printed in the Record at the conclusion of my remarks": the material comes
# after the remarks, not right after the request.
DEFERRED = re.compile(
    r"\b(?:at|to) the (?:end|close|conclusion|completion) of (?:my|these|the) "
    r"(?:remarks|statement|comments|speech)\b"
    r"|\b(?:following|after) (?:my|these|the) (?:remarks|statement|comments|speech)\b",
    re.IGNORECASE,
)
INDENTED = re.compile(r"^ {5,}\S")
# Printed legislative text: a bill or resolution number on its own line, or the
# enacting clause. A senator's own remarks never look like this.
BILL_TEXT = re.compile(
    r"^ {5,}(?:(?:S|H\.R|S\. ?(?:J\. ?|Con\. ?)?Res|H\. ?(?:J\. ?|Con\. ?)?Res)\. ?\d+\s*$"
    r"|Be it enacted by the Senate and House of Representatives)"
)
PARAGRAPH_START = re.compile(r"^  \S")


def spoken_text(text: str) -> str:
    """Stop at the Record's editorial insertion formula inside a turn's text.

    The formula can wrap across print lines or follow a speaker label in the
    same paragraph. Material printed without a formula is cut earlier, from
    the turn's printed lines, by `requested_material`.
    """
    if match := INSERTION_FORMULA.search(text):
        text = text[: match.start()].rstrip()
    return text


def _paragraphs(lines: list[str]) -> list[tuple[int, int]]:
    """Line ranges of printed paragraphs: a blank line ends one, and a two-column
    paragraph start or the first line of an indented block begins one."""
    ranges: list[tuple[int, int]] = []
    start = None
    for index, line in enumerate(lines):
        if not line.strip():
            if start is not None:
                ranges.append((start, index))
                start = None
        elif start is None:
            start = index
        elif PARAGRAPH_START.match(line) or (
            INDENTED.match(line) and not INDENTED.match(lines[index - 1])
        ):
            ranges.append((start, index))
            start = index
    if start is not None:
        ranges.append((start, len(lines)))
    return ranges


def requested_material(lines: list[str]) -> int | None:
    """The line where material the speaker asked to print starts, when the Record
    prints it inside the turn without an editorial formula; otherwise None.

    Such material is printed as a document, indented five or more columns (a
    heading, a letterhead, bill text): right after the request, unless the request
    puts it "at the conclusion of my remarks"; otherwise after the remarks, at the
    end of the turn. Printed bill text (a bill number on its own line, the enacting
    clause) starts the material wherever it comes after the request. An indented
    quotation followed by more of the speaker's own paragraphs stays.
    """
    paragraphs = _paragraphs(lines)
    request = None
    for position, (start, end) in enumerate(paragraphs):
        if INDENTED.match(lines[start]):
            continue
        text = " ".join(line.strip() for line in lines[start:end])
        if INSERTION_REQUEST.search(text):
            request = position if request is None else request
            following = position + 1
            if (
                not DEFERRED.search(text)
                and following < len(paragraphs)
                and INDENTED.match(lines[paragraphs[following][0]])
            ):
                return paragraphs[following][0]  # printed right after the request
    if request is None:
        return None
    # Bill text printed later in the turn, e.g. after "So ordered." or more remarks.
    for index in range(paragraphs[request][1], len(lines)):
        if BILL_TEXT.match(lines[index]):
            return index
    # The speaker's own paragraphs: the first one and those starting two columns in.
    spoken = [
        position
        for position, (start, _) in enumerate(paragraphs)
        if position == 0 or PARAGRAPH_START.match(lines[start])
    ]
    tail = spoken[-1] + 1
    if request <= spoken[-1] and tail < len(paragraphs):
        start = paragraphs[tail][0]
        if INDENTED.match(lines[start]):
            return start  # printed after the remarks, to the end of the turn
    return None


def clean_speech(lines: list[str]) -> str:
    """Unwrap print lines while retaining printed paragraph breaks."""
    paragraphs: list[str] = []
    current: list[str] = []
    for line in lines:
        if not line.strip():
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        # A two-space paragraph start also separates paragraphs without a blank line.
        if line.startswith("  ") and not line.startswith("   ") and current:
            paragraphs.append(" ".join(current))
            current = []
        current.append(line.replace("\x01", "").strip())
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(paragraphs).strip()


def parse_speeches(
    html: str, article: Article, *, exclude_inserted: bool = False
) -> tuple[list[dict], list[dict]]:
    """Return attributed turns and unresolved turns for review.

    A row is a speaker turn within one Record article. No speaker identity is
    carried across articles. Role-only turns are deliberately not senator speech.
    Explicitly inserted documents are omitted. Other indented quotations remain
    in a turn unless exclude_inserted is selected.
    """
    text = record_text(html)
    rows: list[dict] = []
    unresolved: list[dict] = []
    label = ""
    lines: list[str] = []
    has_inserted = False
    submitted = False
    turn = 0

    def finish(*, insertion_boundary: bool = False) -> None:
        nonlocal lines, label, has_inserted, turn
        original_speech = clean_speech(lines)
        if label and original_speech:
            turn += 1
            material = requested_material(lines)
            speech = spoken_text(clean_speech(lines if material is None else lines[:material]))
            # Increment using the original segmentation even when clipping
            # removes an entire turn, so following source IDs remain stable.
            if not speech:
                lines, label, has_inserted = [], "", False
                return
            member = resolve_member(label, article.members)
            row = {
                "date": article.date,
                "senator": member.name if member else "",
                "bioguide_id": member.bioguide_id if member else "",
                "state": member.state if member else "",
                "party": member.party if member else "",
                "speech": speech,
                "speaker_label": label,
                "title": article.title,
                "record_category": article.category,
                "is_submitted_statement": submitted or article.category == "SADDITIONAL",
                "is_procedural": len(speech.split()) < 150 and bool(PROCEDURAL.search(speech)),
                "contains_indented_material": has_inserted,
                "_insertion_request": bool(
                    INSERTION_REQUEST.search(original_speech)
                    and (speech != original_speech or insertion_boundary)
                ),
                "word_count": len(speech.split()),
                "granule_id": article.granule_id,
                "package_id": article.package_id or f"CREC-{article.date}",
                "turn_index": turn,
                "source_url": article.url,
            }
            (rows if member else unresolved).append(row)
        lines, label, has_inserted = [], "", False

    text_lines = text.splitlines()
    after_page = False
    for index, line in enumerate(text_lines):
        if PAGE_MARKER.match(line):
            # A page break is not a paragraph break: drop the blank lines around the
            # marker, so a sentence continued on the next page stays one paragraph.
            while lines and not lines[-1].strip():
                lines.pop()
            after_page = True
            continue
        if after_page and not line.strip():
            continue
        after_page = False
        if SEPARATOR.match(line) or line.strip() == "f":
            finish()
            continue
        match = NAMED_SPEAKER.match(line)
        if match:
            finish()
            label = match["label"]
            submitted = line.startswith("\x01")
            lines = [match["text"]]
            continue
        if ROLE_SPEAKER.match(line) or EDITORIAL.match(line) or MATERIAL_FOLLOWS.match(line):
            finish(
                insertion_boundary=bool(
                    MATERIAL_FOLLOWS.match(line)
                    or INSERTION_FORMULA.search(
                        " ".join(" ".join(text_lines[index : index + 4]).split())
                    )
                )
            )
            continue
        if label:
            if re.match(r"^ {5,}\S", line):
                has_inserted = True
            if not (exclude_inserted and re.match(r"^ {5,}\S", line)):
                lines.append(line)
    finish()
    return rows, unresolved
