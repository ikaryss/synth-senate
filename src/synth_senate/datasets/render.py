"""Prompt templates: one example's inputs -> chat `messages`.

A template fixes the wording: the instruction, the section titles and order, and how
one past vote or speech is written. Templates are versioned: changing the wording
means a new template name (persona_v2), so datasets built with persona_v1 can still
be rebuilt exactly. The messages are model-neutral `{role, content}` pairs; each
model's chat template turns them into tokens at training or inference time.

A switched-off block or field is left out completely (never written as "unknown"),
and so is a section with nothing in it (e.g. no bio version before the vote).
"""

from __future__ import annotations

from collections.abc import Callable

PARTY_NAMES = {"D": "Democrat", "R": "Republican", "I": "Independent"}
CAUCUS_NAMES = {"D": "Democrats", "R": "Republicans"}
GENDER_NAMES = {"F": "female", "M": "male"}
STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "FL": "Florida", "GA": "Georgia",
    "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa",
    "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont",
    "VA": "Virginia", "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin",
    "WY": "Wyoming",
}  # fmt: skip
CUT_MARK = " […]"
VOTE_DOCUMENT_CHARS = 200  # document text in a past-vote line

SYSTEM_V1 = (
    "You predict how a specific U.S. senator votes on a Senate roll-call vote, using only "
    "the information given. Answer with one word: Yea or Nay. In impeachment trials, Yea "
    "means guilty and Nay means not guilty."
)


def cut_text(text: str, max_chars: int) -> str:
    """Shorten `text` to about `max_chars` (-1 = no limit, 0 = nothing).

    Cuts at the last paragraph break, else the last sentence end, else the last space,
    as long as that keeps at least half of the limit; a cut text ends with " […]".
    """
    if max_chars < 0 or len(text) <= max_chars:
        return text
    if max_chars == 0:
        return ""
    window = text[:max_chars]
    half = max_chars // 2
    para = window.rfind("\n\n")
    if para >= half:
        return window[:para].rstrip() + CUT_MARK
    sentence = max(window.rfind(end) for end in (". ", "? ", "! ", ".\n", "?\n", "!\n"))
    if sentence >= half:
        return window[: sentence + 1] + CUT_MARK
    space = window.rfind(" ")
    return (window[:space] if space > 0 else window).rstrip() + CUT_MARK


def vote_line(vote: dict) -> str:
    """One past vote: `[2024-04-22 14:30] On the Cloture Motion H.R. 815 — Making … → Yea`."""
    line = f"[{vote['vote_datetime_et']}] {vote['question_text']}"
    if vote.get("document_text"):
        line += " — " + cut_text(vote["document_text"], VOTE_DOCUMENT_CHARS)
    return f"{line} → {vote['label']}"


def _senator_section(cfg: dict, ex: dict) -> list[str]:
    lines = []
    s, a = cfg["senator"], cfg["affiliations"]
    if s["enabled"]:
        if s["name"]:
            lines.append(f"Name: {ex['name']}")
        if s["gender"] and ex.get("gender") in GENDER_NAMES:
            lines.append(f"Gender: {GENDER_NAMES[ex['gender']]}")
        if s["age"] and ex.get("age") is not None:
            lines.append(f"Age: {ex['age']}")
    if a["enabled"]:
        if a["party"]:
            lines.append(f"Party: {PARTY_NAMES.get(ex['party'], ex['party'])}")
        if a["caucus"]:
            lines.append(f"Caucuses with: {CAUCUS_NAMES[ex['caucus']]}")
        if a["state"]:
            lines.append(f"State: {STATE_NAMES.get(ex['state'], ex['state'])}")
        if a["senate_since"]:
            lines.append(f"In the Senate since: {ex['senate_since'][:4]}")
    return lines


def render_persona_v1(cfg: dict, ex: dict) -> list[dict]:
    """`ex` holds the inputs already chosen and cut by the build (see build.py)."""
    sections = []
    senator = _senator_section(cfg, ex)
    if senator:
        sections.append("SENATOR\n" + "\n".join(senator))
    if ex.get("bio"):
        version_date, text = ex["bio"]
        sections.append(f"BIOGRAPHY (Wikipedia, version of {version_date})\n{text}")
    if ex.get("speeches"):
        parts = [f"[{d}] {title or 'Untitled'}\n{text}" for d, title, text in ex["speeches"]]
        sections.append("RECENT FLOOR SPEECHES (newest first)\n" + "\n\n".join(parts))
    if ex.get("same_measure_votes"):
        lines = [vote_line(v) for v in ex["same_measure_votes"]]
        sections.append("EARLIER VOTES ON THIS MEASURE (newest first)\n" + "\n".join(lines))
    if ex.get("recent_votes"):
        lines = [vote_line(v) for v in ex["recent_votes"]]
        sections.append("RECENT VOTES (newest first)\n" + "\n".join(lines))

    rc = ex["rollcall"]
    vote = [f"Date: {rc['vote_datetime_et']}", f"Question: {rc['question_text']}"]
    if rc.get("vote_title") and rc["vote_title"] != rc["question_text"]:
        vote.append(f"Title: {rc['vote_title']}")
    if rc.get("document_text"):
        vote.append(f"Document: {rc['document_text']}")
    if rc.get("amendment_purpose") and rc["amendment_purpose"] != rc.get("document_text"):
        vote.append(f"Amendment purpose: {rc['amendment_purpose']}")
    vote.append(f"Required majority: {rc['majority_requirement']}")
    sections.append("VOTE TO PREDICT\n" + "\n".join(vote))

    who = ex["name"] if cfg["senator"]["enabled"] and cfg["senator"]["name"] else "the senator"
    sections.append(f"How does {who} vote? Answer Yea or Nay.")
    return [
        {"role": "system", "content": SYSTEM_V1},
        {"role": "user", "content": "\n\n".join(sections)},
        {"role": "assistant", "content": ex["label"]},
    ]


TEMPLATES: dict[str, Callable[[dict, dict], list[dict]]] = {"persona_v1": render_persona_v1}


def render(cfg: dict, ex: dict) -> list[dict]:
    return TEMPLATES[cfg["template"]](cfg, ex)
