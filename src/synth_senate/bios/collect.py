"""Download dated Wikipedia versions of every in-scope senator's article.

For each senator in `processed/senators/senators.parquet` (its `wikipedia_title`):

1. **Edit history** (revision IDs and timestamps only, no text): every edit since
   the first target date, plus the revision that was live on that date. Re-downloaded
   on every run, because new edits keep arriving.
2. **Target dates**: the first day of every year / quarter / month from `scope_start`
   to today (`bios.version_every`), plus any extra `bios.version_dates`, plus the
   current version. For each date, the version live at the END of that day (UTC).
3. **Text**: only the distinct versions picked in step 2, several per request. An
   article not edited between two dates is downloaded once. A batch file never
   changes, so it is downloaded only once.

    data/raw/bios/wikipedia/history/{bioguide_id}_{page:03d}.json
    data/raw/bios/wikipedia/history/{bioguide_id}_asof_{first date}.json
    data/raw/bios/wikipedia/revisions/{bioguide_id}_{batch hash}.json
    (each folder has its manifest.jsonl)
"""

from __future__ import annotations

import bisect
import hashlib
import logging
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

import pandas as pd
import yaml

from synth_senate.bios.parse import parse_revisions, revision_list
from synth_senate.common.config import DEFAULT_CONFIG, Settings
from synth_senate.common.http import Downloader
from synth_senate.common.tables import read_table

log = logging.getLogger(__name__)

PART, SOURCE = "bios", "wikipedia"
HISTORY, REVISIONS = "history", "revisions"
API = "https://en.wikipedia.org/w/api.php"
PERIOD_MONTHS = {"year": 12, "quarter": 3, "month": 1}
CURRENT = "current"
BATCH = 10  # versions per text request (each article can be ~0.3 MB)


# --- configuration -------------------------------------------------------------------


def bios_config(config_path: Path = DEFAULT_CONFIG) -> dict:
    cfg = yaml.safe_load(Path(config_path).read_text()) or {}
    return cfg.get("bios") or {}


def target_dates(start: str, every: str, today: str) -> list[str]:
    """First day of each period (year/quarter/month), from the period containing
    `start` up to `today`, as YYYY-MM-DD."""
    months = PERIOD_MONTHS[every]
    year, month = int(start[:4]), int(start[5:7])
    month = (month - 1) // months * months + 1
    dates = []
    while (day := f"{year:04d}-{month:02d}-01") <= today:
        dates.append(day)
        month += months
        if month > 12:
            year, month = year + (month - 1) // 12, (month - 1) % 12 + 1
    return dates


# --- API URLs ------------------------------------------------------------------------


def _url(**params: str) -> str:
    base = {"action": "query", "format": "json", "formatversion": "2", "prop": "revisions"}
    return f"{API}?{urlencode({**base, **params})}"


def history_url(title: str, oldest: str, cont: dict | None = None) -> str:
    """One page (up to 500) of edits newer than the end of day `oldest`, newest first."""
    params = {
        "titles": title,
        "redirects": "1",
        "rvprop": "ids|timestamp",
        "rvlimit": "max",
        "rvdir": "older",
        "rvend": f"{oldest}T23:59:59Z",
    }
    return _url(**params, **(cont or {}))


def asof_url(title: str, day: str) -> str:
    """The revision live at the end of `day` (IDs and timestamp only)."""
    return _url(
        titles=title,
        redirects="1",
        rvprop="ids|timestamp",
        rvlimit="1",
        rvdir="older",
        rvstart=f"{day}T23:59:59Z",
    )


def text_url(revision_ids: list[str]) -> str:
    return _url(revids="|".join(revision_ids), rvprop="ids|timestamp|content", rvslots="main")


# --- picking versions ----------------------------------------------------------------


def choose(revisions: list[dict], dates: list[str]) -> dict[str, str]:
    """For each date, the revision live at the end of that day; plus `current`.
    Dates before the article existed are left out."""
    revisions = sorted(revisions, key=lambda r: (r["timestamp"], int(r["revision_id"])))
    stamps = [r["timestamp"] for r in revisions]
    picked = {}
    for day in dates:
        i = bisect.bisect_right(stamps, f"{day}T23:59:59Z")
        if i:
            picked[day] = revisions[i - 1]["revision_id"]
    if revisions:
        picked[CURRENT] = revisions[-1]["revision_id"]
    return picked


def read_history(folder: Path, bioguide_id: str) -> list[dict]:
    """All revisions (ID + timestamp) saved for one senator, without duplicates."""
    seen = {}
    for path in sorted(folder.glob(f"{bioguide_id}_*.json")):
        for rev in revision_list(path.read_bytes())[0]:
            seen[rev["revision_id"]] = rev
    return list(seen.values())


def batch_name(bioguide_id: str, revision_ids: list[str]) -> str:
    digest = hashlib.sha1("|".join(revision_ids).encode()).hexdigest()[:12]
    return f"{bioguide_id}_{digest}.json"


# --- collecting ----------------------------------------------------------------------


def load_senators(settings: Settings) -> pd.DataFrame:
    path = settings.processed_dir("senators") / "senators.parquet"
    if not path.exists():
        raise FileNotFoundError(
            f"{path} missing: download it with `hf download synth-senate/data --type dataset "
            '--local-dir data --include "processed/senators/*"`'
        )
    return read_table(path)


def fetch_history(d: Downloader, folder: Path, bioguide_id: str, title: str, first: str) -> None:
    d.fetch(asof_url(title, first), folder / f"{bioguide_id}_asof_{first}.json")
    cont, page = None, 1
    while True:
        path = folder / f"{bioguide_id}_{page:03d}.json"
        d.fetch(history_url(title, first, cont), path, force=True)
        cont = revision_list(path.read_bytes())[1]
        if not cont:
            break
        page += 1
    for stale in folder.glob(f"{bioguide_id}_[0-9][0-9][0-9].json"):
        if int(stale.stem.rsplit("_", 1)[1]) > page:  # history got shorter (deleted edits)
            stale.unlink()


def fetch_texts(d: Downloader, folder: Path, bioguide_id: str, wanted: list[str]) -> None:
    for i in range(0, len(wanted), BATCH):
        chunk = wanted[i : i + BATCH]
        path = folder / batch_name(bioguide_id, chunk)
        d.fetch(text_url(chunk), path)
        got = {r["revision_id"] for r in parse_revisions(path.read_bytes())}
        missing = [r for r in chunk if r not in got]
        if missing and len(chunk) > 1:  # response cut short: get the rest one by one
            for rev in missing:
                d.fetch(text_url([rev]), folder / batch_name(bioguide_id, [rev]))


def collect(
    settings: Settings,
    every: str | None = None,
    dates: list[str] | None = None,
    downloader: Downloader | None = None,
    config_path: Path = DEFAULT_CONFIG,
    today: str | None = None,
) -> None:
    cfg = bios_config(config_path)
    every = every or cfg.get("version_every", "quarter")
    if every not in PERIOD_MONTHS:
        raise ValueError(f"bios.version_every must be one of {sorted(PERIOD_MONTHS)}: {every!r}")
    extra = dates if dates is not None else [str(x) for x in cfg.get("version_dates") or []]
    today = today or date.today().isoformat()
    targets = sorted(set(target_dates(settings.scope_start, every, today)) | set(extra))

    senators = load_senators(settings)
    history_dir = settings.raw_dir(PART, SOURCE, HISTORY)
    text_dir = settings.raw_dir(PART, SOURCE, REVISIONS)
    own = downloader is None
    downloader = downloader or Downloader(settings.user_agent, settings.delay_seconds)
    n_versions = 0
    try:
        for i, s in enumerate(senators.itertuples(index=False), 1):
            if pd.isna(s.wikipedia_title) or not s.wikipedia_title:
                log.warning("%s: no wikipedia_title in senators table, skipped", s.bioguide_id)
                continue
            fetch_history(downloader, history_dir, s.bioguide_id, s.wikipedia_title, targets[0])
            picked = choose(read_history(history_dir, s.bioguide_id), targets)
            if not picked:
                log.warning("%s: no Wikipedia article found (%s)", s.bioguide_id, s.wikipedia_title)
                continue
            wanted = sorted(set(picked.values()), key=int)
            fetch_texts(downloader, text_dir, s.bioguide_id, wanted)
            n_versions += len(wanted)
            if i % 25 == 0:
                log.info("bios: %d/%d senators, %d versions so far", i, len(senators), n_versions)
    finally:
        if own:
            downloader.close()
    log.info(
        "bios: %d senators, %d distinct versions for %d dates (%s, %s to %s) + current",
        len(senators),
        n_versions,
        len(targets),
        every,
        targets[0],
        targets[-1],
    )
