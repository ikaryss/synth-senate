"""Pure functions: MediaWiki API responses -> revisions; wikitext -> plain text.

Cleaning rules (decisions.md D15), each found on real articles:
- Comments and <ref>…</ref> are removed with regexes BEFORE parsing. One unclosed
  tag made the parser swallow the rest of an article (Gallego, 2023: 4,069 raw words
  -> 193 cleaned words). A ref tag never spans a line break, a <ref>…</ref> match
  never runs across another <ref, and the tags of unclosed or broken refs are removed
  on their own, so a broken ref can't delete the text after it (Burr).
- Each top-level section is kept WITH its sub-sections (=== … ===). Keeping only the
  top level lost up to 90% of some articles.
- End-matter sections (References, External links, See also, …) are skipped.
- Templates (infobox, citations, pronunciation guides) and images are removed.
  Images are removed at any depth: unclosed markup (`'''<ref>…</ref>'''` becomes six
  apostrophes once the ref is removed) can make the parser nest the rest of the
  article, and a missed image link inside a paragraph used to take the whole
  paragraph with it (Moran, Kerry). Leftover bold/italic marks are removed.
"""

from __future__ import annotations

import json
import re

import mwparserfromhell

from synth_senate.common.http import InvalidResponse, RetryLater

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


def check_response(response) -> None:
    """`validate` check for Downloader.fetch. MediaWiki answers errors with HTTP 200
    and an error body, which must never be saved as data: temporary errors (rate
    limit, server lag, internal errors) are retried, any other error stops the run."""
    try:
        data = response.json()
    except ValueError as e:  # e.g. a cut-off answer
        raise RetryLater(f"answer is not JSON ({e})") from e
    error = data.get("error") if isinstance(data, dict) else None
    if error:
        code = str(error.get("code", ""))
        message = f"MediaWiki API error {code}: {error.get('info', '')}"
        if code in {"ratelimited", "maxlag"} or code.startswith("internal_api_error"):
            raise RetryLater(message)
        raise InvalidResponse(message)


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


def page_id(raw: bytes) -> int | None:
    """The article's page ID in a history or as-of answer (None if there is no article)."""
    pages = _load(raw).get("query", {}).get("pages", [])
    if not pages or pages[0].get("missing") or pages[0].get("invalid"):
        return None
    return pages[0].get("pageid")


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


# Ref tags. The name must end right after "ref" (so <references /> is untouched), and
# a tag never spans a line break or another tag: `<ref name="x"/` with its ">" missing
# used to run on to the next ">" and delete the paragraph after it (Burr, 2016).
# Anything else may appear inside a tag, because real articles have malformed ones:
# <ref name>, <ref name=Providence Journal>, <ref name="a”>.
_TAG = r"<ref(?![\w-])(?:\s[^<>\n]*)?"
_REF_SELF_CLOSING = re.compile(_TAG + r"/>", re.I)
# A <ref>…</ref> pair, never running across another <ref (an unclosed ref would
# otherwise swallow everything up to the next </ref>).
_REF_PAIR = re.compile(_TAG + r">(?:(?!<ref[\s>/]).)*?</ref\s*>", re.S | re.I)
# A bare "<ref" directly followed by another tag (Reid 2024: `<ref <ref name="x">`);
# removed first, while the next tag is still there.
_REF_BARE = re.compile(r"<ref(?![\w-])\s*(?=<)", re.I)
# What is left of unclosed or broken refs: remove the tag only, keep the text. A
# self-closing tag without its ">" is removed up to its "/"; a bare "<ref" at the end of
# a line on its own.
_REF_LEFTOVER = re.compile(
    _TAG + r"/?>|</ref\s*>|<ref(?![\w-])(?:\s[^<>\n/]*)?/(?=\s|\Z)"
    r"|<ref(?![\w-])\s*(?=\n|\Z)",
    re.I,
)
# Markup inside <nowiki>…</nowiki> is text, not tags: a citation quoting "<ref>" in
# nowiki (Kim 2024) must not count as another ref.
_NOWIKI = re.compile(r"<nowiki>(.*?)</nowiki>", re.S | re.I)


def _escape_nowiki(match: re.Match) -> str:
    return "<nowiki>" + match.group(1).replace("<", "&lt;").replace(">", "&gt;") + "</nowiki>"


def _pre_clean(wikitext: str) -> str:
    wikitext = re.sub(r"<!--.*?-->", "", wikitext, flags=re.S)
    wikitext = _NOWIKI.sub(_escape_nowiki, wikitext)
    wikitext = _REF_BARE.sub("", wikitext)
    wikitext = _REF_SELF_CLOSING.sub("", wikitext)
    wikitext = _REF_PAIR.sub("", wikitext)
    return _REF_LEFTOVER.sub("", wikitext)


def wikitext_to_plain(wikitext: str) -> str:
    code = mwparserfromhell.parse(_pre_clean(wikitext))

    for link in code.filter_wikilinks():  # at any depth, not only top level
        if str(link.title).strip().lower().startswith(("file:", "image:", "category:")):
            try:
                code.remove(link)
            except ValueError:  # already removed together with an enclosing link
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
    text = re.sub(r"<ref(?![\w-])\s*", "", text)  # a lone "<ref" from garbled wikitext
    # Leftover image caption lines ("thumb|left|Caption"), never a paragraph that merely
    # contains an image: only short option fields may come before "thumb|".
    text = re.sub(r"^(?:[^|\n]{0,40}\|)*thumb(?:nail)?\|.*$", "", text, flags=re.M)
    text = re.sub("[\u200b-\u200f\u2060\ufeff]", "", text)  # invisible characters
    # Leftover bold/italic marks: Register'''s -> Register's, Ethics''''Political ->
    # Ethics Political, News'', -> News,
    text = re.sub(r"'{2,}(?=s\b)", "'", text)
    text = re.sub(r"(?<=\w)'{2,}(?=\w)", " ", text)
    text = re.sub(r"'{2,}", "", text)
    for _ in range(2):  # removed templates can leave "((); born" -> "(; born" -> "(born"
        text = re.sub(r"\(\s*\)", "", text)
        text = re.sub(r"\(\s*[;,]\s*", "(", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
