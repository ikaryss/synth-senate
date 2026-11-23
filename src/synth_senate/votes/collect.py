"""Download senate.gov roll-call vote XML, one folder per session.

For each session: download the vote list (menu) again every time, because the
current session keeps growing. Then download every listed vote that isn't on disk
yet; past votes don't change, so they are never downloaded twice (unless --force).

    data/raw/votes/senate-xml/{congress}-{session}/vote_menu.xml
    data/raw/votes/senate-xml/{congress}-{session}/vote_{congress}_{session}_{nnnnn}.xml
    data/raw/votes/senate-xml/{congress}-{session}/manifest.jsonl
"""

from __future__ import annotations

import logging
from pathlib import Path

from synth_senate.common.config import Settings
from synth_senate.common.http import Downloader, NotFound
from synth_senate.votes.parse import parse_menu

log = logging.getLogger(__name__)

PART, SOURCE = "votes", "senate-xml"
BASE_URL = "https://www.senate.gov/legislative/LIS"
MENU_FILE = "vote_menu.xml"


def menu_url(congress: int, session: int) -> str:
    return f"{BASE_URL}/roll_call_lists/vote_menu_{congress}_{session}.xml"


def vote_file(congress: int, session: int, roll: int) -> str:
    return f"vote_{congress}_{session}_{roll:05d}.xml"


def vote_url(congress: int, session: int, roll: int) -> str:
    return (
        f"{BASE_URL}/roll_call_votes/vote{congress}{session}/{vote_file(congress, session, roll)}"
    )


def session_dir(settings: Settings, congress: int, session: int) -> Path:
    return settings.raw_dir(PART, SOURCE, f"{congress}-{session}")


def sessions(settings: Settings, congress: int | None, session: int | None) -> list[tuple]:
    first, last = (congress, congress) if congress else settings.congresses
    return [(c, s) for c in range(first, last + 1) for s in ([session] if session else [1, 2])]


def collect_session(
    downloader: Downloader, settings: Settings, congress: int, session: int, force: bool = False
) -> int:
    """Download one session. Returns the number of vote files downloaded."""
    folder = session_dir(settings, congress, session)
    try:
        downloader.fetch(menu_url(congress, session), folder / MENU_FILE, force=True)
    except NotFound:
        log.info(
            "%s-%s: no vote list on senate.gov (session not started?), skipped", congress, session
        )
        return 0
    rolls = parse_menu((folder / MENU_FILE).read_bytes())
    downloaded = 0
    for i, roll in enumerate(rolls, 1):
        path = folder / vote_file(congress, session, roll)
        if downloader.fetch(vote_url(congress, session, roll), path, force=force):
            downloaded += 1
            if downloaded % 50 == 0:
                log.info("%s-%s: %d/%d", congress, session, i, len(rolls))
    log.info("%s-%s: %d votes listed, %d downloaded now", congress, session, len(rolls), downloaded)
    return downloaded


def collect(
    settings: Settings,
    congress: int | None = None,
    session: int | None = None,
    force: bool = False,
    downloader: Downloader | None = None,
) -> None:
    own = downloader is None
    downloader = downloader or Downloader(settings.user_agent, settings.delay_seconds)
    try:
        for c, s in sessions(settings, congress, session):
            collect_session(downloader, settings, c, s, force=force)
    finally:
        if own:
            downloader.close()
