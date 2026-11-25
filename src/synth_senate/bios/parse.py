"""Pure functions: MediaWiki API responses -> revisions; wikitext -> plain text.

Cleaning rules (decisions.md D15), each found on real articles:
- Comments and <ref>…</ref> are removed with regexes BEFORE parsing. One unclosed
  tag made the parser swallow the rest of an article (Gallego, 2023: 4,069 raw words
  -> 193 cleaned words).
- Each top-level section is kept WITH its sub-sections (=== … ===). Keeping only the
  top level lost up to 90% of some articles.
- End-matter sections (References, External links, See also, …) are skipped.
- Templates (infobox, citations, pronunciation guides) and images are removed.
"""

from __future__ import annotations

import json
import re

import mwparserfromhell

# Sections at the end of an article that are not biography text.
DROP_SECTIONS = {
    "references",
    "notes",
    "external links",
    "see also",
    "further reading",
    "bibliography",
    "citations",
    "sources",
    "works cited",
    "footnotes",
    "electoral history",
}


class NoRevision(ValueError):
    """The API answered with an error instead of revisions."""


def _load(raw: bytes) -> dict:
    data = json.loads(raw)
    if "error" in data:
        raise NoRevision(f"API error: {data['error'].get('info', data['error'])}")
    return data


def revision_list(raw: bytes) -> tuple[list[dict], dict | None]:
    """An edit-history response -> ([{revision_id, timestamp}], continue-parameters).
    A missing page gives an empty list."""
    data = _load(raw)
    pages = data.get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing") or pages[0].get("invalid"):
        return [], None
    revisions = [
        {"revision_id": str(r["revid"]), "timestamp": r["timestamp"]}
        for r in pages[0].get("revisions", [])
    ]
    return revisions, data.get("continue")


def parse_revisions(raw: bytes) -> list[dict]:
    """A text response (one or more revisions) -> [{revision_id, timestamp, wikitext}].
    Revisions whose text isn't in the response (hidden by Wikipedia, or the response
    was cut short) are left out."""
    out = []
    for page in _load(raw).get("query", {}).get("pages", []):
        for rev in page.get("revisions", []):
            main = rev.get("slots", {}).get("main", {})
            if "content" in main:
                out.append(
                    {
                        "revision_id": str(rev["revid"]),
                        "timestamp": rev["timestamp"],
                        "wikitext": main["content"],
                    }
                )
    return out


def is_redirect(wikitext: str) -> bool:
    """A redirect is not a biography. Common for candidates: the title pointed to an
    election page until the person got their own article (Moreno, Sheehy)."""
    return wikitext.lstrip().upper().startswith("#REDIRECT")


def _pre_clean(wikitext: str) -> str:
    wikitext = re.sub(r"<!--.*?-->", "", wikitext, flags=re.S)
    wikitext = re.sub(r"<ref(?:\s[^>]*)?/>", "", wikitext, flags=re.I)
    return re.sub(r"<ref(?:\s[^>]*)?>.*?</ref\s*>", "", wikitext, flags=re.S | re.I)


def wikitext_to_plain(wikitext: str) -> str:
    code = mwparserfromhell.parse(_pre_clean(wikitext))

    for link in code.filter_wikilinks(recursive=False):
        if str(link.title).strip().lower().startswith(("file:", "image:", "category:")):
            try:
                code.remove(link)
            except ValueError:
                pass

    kept = []
    for section in code.get_sections(levels=[2], include_lead=True, flat=False):
        headings = section.filter_headings(recursive=False)
        if headings and str(headings[0].title).strip().lower() in DROP_SECTIONS:
            continue
        kept.append(str(section))

    text = mwparserfromhell.parse("".join(kept)).strip_code(normalize=True, collapse=True)
    text = re.sub(r"^=+\s*(.*?)\s*=+\s*$", r"\1", text, flags=re.M)  # leftover headings
    text = re.sub(r"<ref[^>]*/?>|</ref>", "", text)  # stray ref tags
    text = re.sub(r"^.*\bthumb\|.*$", "", text, flags=re.M)  # broken image lines
    text = re.sub("[\u200b-\u200f\u2060\ufeff]", "", text)  # invisible characters
    for _ in range(2):  # removed templates can leave "((); born" -> "(; born" -> "(born"
        text = re.sub(r"\(\s*\)", "", text)
        text = re.sub(r"\(\s*[;,]\s*", "(", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
