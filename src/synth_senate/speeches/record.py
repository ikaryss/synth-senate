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
    r"There being no objection,|Without objection, it was so ordered|"
    r"The (?:bill|resolution|amendment|motion|nomination|question|clerk|"
    r"assistant|legislative|senior assistant|executive clerk|Presiding Officer) "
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
    Indented quotations remain in a turn unless exclude_inserted is selected.
    """
    text = record_text(html)
    rows: list[dict] = []
    unresolved: list[dict] = []
    label = ""
    lines: list[str] = []
    has_inserted = False
    submitted = False
    turn = 0

    def finish() -> None:
        nonlocal lines, label, has_inserted, turn
        speech = clean_speech(lines)
        if label and speech:
            turn += 1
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
                "word_count": len(speech.split()),
                "granule_id": article.granule_id,
                "package_id": article.package_id or f"CREC-{article.date}",
                "turn_index": turn,
                "source_url": article.url,
            }
            (rows if member else unresolved).append(row)
        lines, label, has_inserted = [], "", False

    for line in text.splitlines():
        if PAGE_MARKER.match(line):
            continue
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
        if ROLE_SPEAKER.match(line) or EDITORIAL.match(line):
            finish()
            continue
        if label:
            if re.match(r"^ {5,}\S", line):
                has_inserted = True
            if not (exclude_inserted and re.match(r"^ {5,}\S", line)):
                lines.append(line)
    finish()
    return rows, unresolved
