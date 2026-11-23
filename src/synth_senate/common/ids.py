"""Shared ID formats (docs/schema.md, decisions.md D6).

- vote_id:    s{congress}-{session}-{roll:05d}          e.g. s119-1-00001
- measure_id: {congress}-{type}-{number}                e.g. 119-s-5, 118-samdt-1384
              partitioned nominations keep the part:    e.g. 119-pn-11-13
              treaty documents use the Congress that received them:
              'Treaty Doc. 114-12' (voted in the 115th) -> 114-treatydoc-12
"""

from __future__ import annotations

import re

# senate.gov document type (spaces removed) -> Congress.gov lowercase type code.
MEASURE_TYPES = {
    "S.": "s",
    "H.R.": "hr",
    "S.J.Res.": "sjres",
    "H.J.Res.": "hjres",
    "S.Res.": "sres",
    "H.Res.": "hres",
    "S.Con.Res.": "sconres",
    "H.Con.Res.": "hconres",
    "PN": "pn",
    "S.Amdt.": "samdt",
    "TreatyDoc.": "treatydoc",
}

VOTE_ID_RE = re.compile(r"^s(\d{2,3})-([12])-(\d{5})$")
MEASURE_ID_RE = re.compile(
    r"^\d{2,3}-(?:(?:" + "|".join(t for t in MEASURE_TYPES.values() if t != "pn") + r")-\d+"
    r"|pn-\d+(?:-\d+)?)$"
)
# "S. 1197", "H.R. 815", "S.Con.Res. 8", "S.Amdt. 2175", "PN11-13", "PN 527"
_REF_RE = re.compile(r"^\s*([A-Za-z. ]+?)\s*(\d+(?:-\d+)?)\s*$")


class UnknownDocumentType(ValueError):
    """A document type that is not in MEASURE_TYPES; add it there and to schema.md."""


def vote_id(congress: int, session: int, roll_number: int) -> str:
    return f"s{congress}-{session}-{roll_number:05d}"


def measure_id(congress: int, document_type: str, number: str) -> str:
    """Build a measure_id from senate.gov's document type and number."""
    type_code = MEASURE_TYPES.get(document_type.replace(" ", ""))
    if type_code is None:
        raise UnknownDocumentType(f"unknown document type {document_type!r} (number {number!r})")
    number = number.strip()
    if type_code == "treatydoc" and re.fullmatch(r"\d+-\d+", number):
        received_in, number = number.split("-")
        congress = int(received_in)
    result = f"{congress}-{type_code}-{number}"
    if not MEASURE_ID_RE.match(result):
        raise UnknownDocumentType(f"unexpected number {number!r} for type {document_type!r}")
    return result


def measure_id_from_ref(congress: int, ref: str) -> str:
    """Build a measure_id from a printed reference such as 'S. 1197' or 'PN11-13'."""
    match = _REF_RE.match(ref)
    if not match:
        raise UnknownDocumentType(f"cannot parse document reference {ref!r}")
    return measure_id(congress, match.group(1), match.group(2))
