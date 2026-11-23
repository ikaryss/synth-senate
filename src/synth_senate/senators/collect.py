"""Download the congress-legislators files (current + historical members).

Both files change when members join, leave or switch party, so they are always
downloaded again. The Hugging Face repo's history keeps the earlier versions.
"""

from __future__ import annotations

import logging

from synth_senate.common.config import Settings
from synth_senate.common.http import Downloader

log = logging.getLogger(__name__)

PART, SOURCE = "senators", "congress-legislators"
BASE_URL = "https://unitedstates.github.io/congress-legislators"
FILES = ["legislators-current.json", "legislators-historical.json"]


def collect(settings: Settings, downloader: Downloader | None = None) -> None:
    folder = settings.raw_dir(PART, SOURCE)
    own = downloader is None
    downloader = downloader or Downloader(settings.user_agent, settings.delay_seconds)
    try:
        for name in FILES:
            downloader.fetch(f"{BASE_URL}/{name}", folder / name, force=True)
            log.info("downloaded %s", folder / name)
    finally:
        if own:
            downloader.close()
