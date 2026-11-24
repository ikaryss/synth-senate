"""Download dated Wikipedia versions of every in-scope senator's article.

For each senator in `processed/senators/senators.parquet` (its `wikipedia_title`):

- one file per requested date: the last revision saved on or before the END of that
  day (UTC). Past revisions never change, so these files are downloaded only once.
- one file with the current revision. It changes, so it is downloaded again on every
  run (the Hugging Face history keeps earlier copies).

Which dates to collect is an input (decisions.md D15): `--dates` on the command line,
or `bios.version_dates` in configs/project.yaml. Nothing is hardcoded.

    data/raw/bios/wikipedia/{bioguide_id}_asof_{YYYY-MM-DD}.json
    data/raw/bios/wikipedia/{bioguide_id}_current.json
    data/raw/bios/wikipedia/manifest.jsonl
"""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlencode

import pandas as pd
import yaml

from synth_senate.common.config import DEFAULT_CONFIG, Settings
from synth_senate.common.http import Downloader
from synth_senate.common.tables import read_table

log = logging.getLogger(__name__)

PART, SOURCE = "bios", "wikipedia"
API = "https://en.wikipedia.org/w/api.php"
CURRENT = "current"


def version_dates(config_path: Path = DEFAULT_CONFIG) -> list[str]:
    """Dates listed under `bios: version_dates:` in the project config (may be empty)."""
    cfg = yaml.safe_load(Path(config_path).read_text()) or {}
    return [str(d) for d in (cfg.get("bios") or {}).get("version_dates") or []]


def file_name(bioguide_id: str, as_of: str | None) -> str:
    """`as_of` is a YYYY-MM-DD date, or None for the current revision."""
    return f"{bioguide_id}_{CURRENT}.json" if as_of is None else f"{bioguide_id}_asof_{as_of}.json"


def revision_url(title: str, as_of: str | None) -> str:
    """MediaWiki API URL for the last revision on or before the end of `as_of` (UTC)."""
    params = {
        "action": "query",
        "format": "json",
        "formatversion": "2",
        "prop": "revisions",
        "rvprop": "ids|timestamp|content",
        "rvslots": "main",
        "rvlimit": "1",
        "redirects": "1",
        "titles": title,
    }
    if as_of is not None:
        params["rvstart"] = f"{as_of}T23:59:59Z"
        params["rvdir"] = "older"
    return f"{API}?{urlencode(params)}"


def load_senators(settings: Settings) -> pd.DataFrame:
    path = settings.processed_dir("senators") / "senators.parquet"
    if not path.exists():
        raise FileNotFoundError(
            f"{path} missing: download it with `hf download synth-senate/data --type dataset "
            '--local-dir data --include "processed/senators/*"`'
        )
    return read_table(path)


def collect(
    settings: Settings,
    dates: list[str] | None = None,
    downloader: Downloader | None = None,
    config_path: Path = DEFAULT_CONFIG,
) -> None:
    dates = sorted(set(dates if dates else version_dates(config_path)))
    if not dates:
        log.warning("no past dates given (--dates or bios.version_dates): current versions only")
    senators = load_senators(settings)
    folder = settings.raw_dir(PART, SOURCE)
    own = downloader is None
    downloader = downloader or Downloader(settings.user_agent, settings.delay_seconds)
    try:
        for i, s in enumerate(senators.itertuples(index=False), 1):
            if pd.isna(s.wikipedia_title) or not s.wikipedia_title:
                log.warning("%s: no wikipedia_title in senators table, skipped", s.bioguide_id)
                continue
            for as_of in [*dates, None]:
                downloader.fetch(
                    revision_url(s.wikipedia_title, as_of),
                    folder / file_name(s.bioguide_id, as_of),
                    force=as_of is None,  # the current version changes; past ones don't
                )
            if i % 25 == 0:
                log.info("bios: %d/%d senators", i, len(senators))
    finally:
        if own:
            downloader.close()
    log.info("bios: %d senators, dates %s + current -> %s", len(senators), dates, folder)
