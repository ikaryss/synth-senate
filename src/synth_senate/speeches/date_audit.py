"""Pure, reproducible audit of two known overnight Record date ambiguities.

This sidecar does not change the speeches table or infer dates for nearby turns.
Its explicit scopes are evidence-backed exceptions, not a general date detector.
"""

from __future__ import annotations

import pandas as pd

_SCOPES = (
    {
        "package_id": "CREC-2020-10-25",
        "scope": "part II",
        "prefix": "CREC-2020-10-25:CREC-2020-10-25-pt2-",
        "session_date": "2020-10-25",
        "evidence_id": "CREC-2020-10-25:CREC-2020-10-25-pt2-PgS6554:30",
        "phrase": "today, Monday, October 26, 2020",
        "evidence_kind": "speaker_explicit_calendar_date",
        "asserted_calendar_date": "2020-10-26",
        "needed_source_urls": [
            "https://www.govinfo.gov/content/pkg/CREC-2020-10-25/html/CREC-2020-10-25-pt2-PgS6554.htm",
            "https://www.govinfo.gov/content/pkg/CREC-2020-10-25/html/CREC-2020-10-25-pt2-PgS6603-3.htm",
            "https://www.govinfo.gov/content/pkg/CREC-2020-10-25/pdf/CREC-2020-10-25-pt2-PgS6507-3.pdf",
        ],
    },
    {
        "package_id": "CREC-2021-03-05",
        "scope": "whole package, including an overnight main debate",
        "prefix": "CREC-2021-03-05:CREC-2021-03-05-",
        "session_date": "2021-03-05",
        "evidence_id": "CREC-2021-03-05:CREC-2021-03-05-pt1-PgS1219-2:295",
        "phrase": "on Saturday morning",
        "evidence_kind": "speaker_weekday_reference_during_overnight_proceeding",
        # The words say a weekday, not an ISO date. No date arithmetic here.
        "asserted_calendar_date": None,
        "needed_source_urls": [
            "https://www.govinfo.gov/metadata/pkg/CREC-2021-03-05/mods.xml",
            "https://www.govinfo.gov/content/pkg/CREC-2021-03-05/html/CREC-2021-03-05-pt1-PgS1219-2.htm",
            "https://www.govinfo.gov/content/pkg/CREC-2021-03-05/html/CREC-2021-03-05-pt1-PgS1407-2.htm",
        ],
    },
)


def _excerpt(text: str, phrase: str) -> str:
    position = text.find(phrase)
    if position < 0:
        raise ValueError(f"Known date-audit evidence phrase is absent: {phrase!r}")
    start = text.rfind("\n\n", 0, position)
    start = start + 2 if start >= 0 else 0
    end = text.find("\n\n", position)
    excerpt = text[start : end if end >= 0 else len(text)]
    if len(excerpt) > 300:
        excerpt = excerpt[:300].rsplit(" ", 1)[0]
    return excerpt


def build_date_audit(df: pd.DataFrame) -> dict:
    """Describe present affected IDs without changing a validated speech frame.

    Input is the final validated frame, including ``_retrieved_at``. Output is
    JSON-serializable and independent of row order and the current clock. If a
    known evidence ID is present its expected phrase must still be in its text.
    A selected range may contain affected turns without the evidence turn; the
    report identifies that absence instead of inventing an excerpt.
    """
    packages = []
    for case in _SCOPES:
        affected = df.loc[df.speech_id.str.startswith(case["prefix"])]
        if affected.empty:
            continue
        evidence = []
        matching = affected.loc[affected.speech_id == case["evidence_id"]]
        if not matching.empty:
            row = matching.iloc[0]
            granule = row.speech_id.split(":")[1]
            evidence.append(
                {
                    "speech_id": row.speech_id,
                    "kind": case["evidence_kind"],
                    "excerpt": _excerpt(row.text, case["phrase"]),
                    "asserted_calendar_date": case["asserted_calendar_date"],
                    "source_url": (
                        f"https://www.govinfo.gov/content/pkg/{case['package_id']}"
                        f"/html/{granule}.htm"
                    ),
                    "original_retrieved_at": row["_retrieved_at"],
                }
            )
        packages.append(
            {
                "package_id": case["package_id"],
                "scope": case["scope"],
                "session_date": case["session_date"],
                "table_speech_dates": sorted(affected.speech_date.unique().tolist()),
                "affected_turn_count": len(affected),
                "affected_speech_ids": sorted(affected.speech_id.tolist()),
                "unresolved_calendar_date": True,
                "expected_evidence_speech_id": case["evidence_id"],
                "evidence_turn_present": not matching.empty,
                "evidence": evidence,
                "needed_source_urls": list(case["needed_source_urls"]),
            }
        )
    return {
        "format_version": 1,
        "session_date_convention": (
            "speech_date uses the printed Senate calendar/session date. Overnight "
            "proceedings can continue into a later calendar day within one book or article."
        ),
        "nonexhaustive_warning": (
            "Only two known ambiguous scopes are listed. Dates outside these scopes "
            "have not been certified by this audit as exact per-turn calendar dates."
        ),
        "recommendation": (
            "Exclude the listed affected_speech_ids from strict date-only historical "
            "context until their calendar dates have been reviewed."
        ),
        "affected_turn_count": sum(item["affected_turn_count"] for item in packages),
        "packages": packages,
    }
