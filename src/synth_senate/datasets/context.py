"""Time-safe lookups for one senator (time rule 2, docs/schema.md).

For an example whose vote is at time t on date d:
- votes count as past only with an earlier `vote_datetime_et` (two roll calls in the
  same minute are not past for each other);
- date-only rows (bios, speeches) count only with an earlier date, so nothing from the
  vote's own day is used;
- the affiliation is the one period with valid_from <= d < valid_to; `valid_to` is not
  returned, because it can reveal a later party switch or departure.

All rows are kept sorted, and every lookup is a binary search for the first row that
is *not* earlier, so it can't return the example's own row or anything later.
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from synth_senate.common.checks import CheckFailed


def take_last(items: list, limit: int) -> list:
    """The last `limit` items (-1 = all, 0 = none), newest first."""
    if limit == 0:
        return []
    chosen = items if limit < 0 else items[-limit:]
    return list(reversed(chosen))


class History:
    """One senator's dated rows: labeled votes, affiliations, bio versions, speeches."""

    def __init__(
        self,
        bioguide_id: str,
        votes: pd.DataFrame,
        affiliations: pd.DataFrame,
        bios: pd.DataFrame | None = None,
        speeches: pd.DataFrame | None = None,
    ):
        self.bioguide_id = bioguide_id
        self.votes = votes.sort_values(["vote_datetime_et", "vote_id"], kind="stable").reset_index(
            drop=True
        )
        self.vote_times = self.votes["vote_datetime_et"].to_numpy(dtype=str)
        self.by_measure: dict[str, np.ndarray] = {
            m: np.asarray(idx)
            for m, idx in self.votes.groupby("measure_id", dropna=True).indices.items()
        }

        aff = affiliations.sort_values("valid_from")
        self.aff_from = aff["valid_from"].to_numpy(dtype=str)
        self.aff_to = aff["valid_to"].to_numpy(dtype=str)
        self.aff_rows = aff[["party", "caucus", "state"]].to_dict("records")

        if bios is not None:
            bios = bios.sort_values("version_date", kind="stable").reset_index(drop=True)
            self.bio_dates = bios["version_date"].to_numpy(dtype=str)
        else:
            self.bio_dates = np.array([], dtype=str)
        self.bios = bios

        if speeches is not None:
            speeches = speeches.sort_values(["speech_date", "speech_id"], kind="stable")
            speeches = speeches.reset_index(drop=True)
            self.speech_dates = speeches["speech_date"].to_numpy(dtype=str)
        else:
            self.speech_dates = np.array([], dtype=str)
        self.speeches = speeches

    def affiliation_on(self, day: str) -> dict:
        """Party, caucus, state on `day`, and `senate_since` (first day in the Senate)."""
        hits = [i for i in range(len(self.aff_from)) if self.aff_from[i] <= day < self.aff_to[i]]
        if len(hits) != 1:
            raise CheckFailed(
                f"affiliations: {self.bioguide_id} has {len(hits)} periods covering {day}"
            )
        return {**self.aff_rows[hits[0]], "senate_since": str(self.aff_from[0])}

    def past_votes(
        self, when: str, measure_id: str | None, recent: int, same_measure: int
    ) -> tuple[list[int], list[int]]:
        """Row numbers of earlier votes, newest first: (same measure, other recent).

        A vote shown in the same-measure list is not repeated in the recent list.
        """
        end = int(np.searchsorted(self.vote_times, when, side="left"))
        same: list[int] = []
        if measure_id is not None and measure_id in self.by_measure:
            rows = self.by_measure[measure_id]
            same = take_last([int(r) for r in rows[rows < end]], same_measure)
        if recent == 0:
            return same, []
        shown = set(same)
        others: list[int] = []
        for row in range(end - 1, -1, -1):
            if row in shown:
                continue
            others.append(row)
            if recent > 0 and len(others) == recent:
                break
        return same, others

    def bio_before(self, day: str) -> int | None:
        """Row number of the newest bio version dated before `day`, if any."""
        i = int(np.searchsorted(self.bio_dates, day, side="left")) - 1
        return i if i >= 0 else None

    def speeches_before(self, day: str, k: int, lookback_days: int) -> list[int]:
        """Row numbers of the newest k speeches dated before `day`, newest first."""
        end = int(np.searchsorted(self.speech_dates, day, side="left"))
        start = 0
        if lookback_days >= 0:
            earliest = (date.fromisoformat(day) - timedelta(days=lookback_days)).isoformat()
            start = int(np.searchsorted(self.speech_dates, earliest, side="left"))
        return take_last(list(range(start, end)), k)
