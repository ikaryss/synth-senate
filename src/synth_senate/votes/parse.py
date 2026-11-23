"""Parse senate.gov vote XML into plain dicts. Pure functions, no I/O.

What is voted on (`measure_id`, `amendment_id`, decisions.md D7):
- Amendment votes (`amendment_number` set): `amendment_id` is the amendment and
  `measure_id` the bill it amends (`amendment_to_document_number`). Older files
  leave `document_type` empty for these; newer ones use `S.Amdt.` with no number.
- Otherwise, exactly one `<document>` with a type: that document.
- No document (e.g. motion to adjourn) or several documents (en bloc nominations):
  `measure_id` is null. The vote's own description is kept in `document_text`.
- A document type not in common.ids.MEASURE_TYPES fails the build.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime

from synth_senate.common.ids import measure_id, measure_id_from_ref, vote_id

NO_PURPOSE = "No Statement of Purpose on File."


def _text(element: ET.Element | None, path: str) -> str | None:
    """Whitespace-normalized text of a child element, or None if missing/empty."""
    if element is None:
        return None
    found = element.find(path)
    if found is None or found.text is None:
        return None
    text = " ".join(found.text.split())
    return text or None


def parse_vote_datetime(raw: str) -> str:
    """'February 13, 2024,  05:14 AM' -> '2024-02-13 05:14' (Eastern time, as published)."""
    return datetime.strptime(" ".join(raw.split()), "%B %d, %Y, %I:%M %p").strftime(
        "%Y-%m-%d %H:%M"
    )


def parse_menu(xml: bytes) -> list[int]:
    """Roll numbers listed in a session's vote menu, ascending."""
    root = ET.fromstring(xml)
    return sorted(int(v.findtext("vote_number")) for v in root.iter("vote"))


def _what_is_voted_on(root: ET.Element, congress: int) -> tuple[str | None, str | None]:
    amendment = root.find("amendment")
    amendment_number = _text(amendment, "amendment_number")
    if amendment_number:
        amended = _text(amendment, "amendment_to_document_number")
        return (
            measure_id_from_ref(congress, amended) if amended else None,
            measure_id_from_ref(congress, amendment_number),
        )
    documents = []
    for doc in root.findall("document"):
        doc_type = _text(doc, "document_type")
        if doc_type:
            doc_congress = int(_text(doc, "document_congress") or congress)
            documents.append(
                measure_id(doc_congress, doc_type, _text(doc, "document_number") or "")
            )
    return (documents[0] if len(documents) == 1 else None), None


def parse_vote(xml: bytes) -> dict:
    """One vote file -> {'rollcall': {...}, 'members': [...], 'counts': {...}}."""
    root = ET.fromstring(xml)
    congress = int(_text(root, "congress"))
    session = int(_text(root, "session"))
    roll = int(_text(root, "vote_number"))
    vote_datetime = parse_vote_datetime(_text(root, "vote_date"))
    measure, amendment = _what_is_voted_on(root, congress)
    purpose = _text(root.find("amendment"), "amendment_purpose")
    rollcall = {
        "vote_id": vote_id(congress, session, roll),
        "congress": congress,
        "session": session,
        "roll_number": roll,
        "vote_datetime_et": vote_datetime,
        "vote_date": vote_datetime[:10],
        "question": _text(root, "question"),
        "question_text": _text(root, "vote_question_text"),
        "vote_title": _text(root, "vote_title"),
        "document_text": _text(root, "vote_document_text"),
        "amendment_purpose": None if purpose == NO_PURPOSE else purpose,
        "majority_requirement": _text(root, "majority_requirement"),
        "measure_id": measure,
        "amendment_id": amendment,
    }
    members = [
        {
            "lis_id": _text(m, "lis_member_id"),
            "position": _text(m, "vote_cast"),
            "name_raw": _text(m, "member_full"),
        }
        for m in root.iter("member")
    ]
    count = root.find("count")
    counts = {key: int(_text(count, key) or 0) for key in ("yeas", "nays", "present", "absent")}
    return {"rollcall": rollcall, "members": members, "counts": counts}
