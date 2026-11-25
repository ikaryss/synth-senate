"""A polite downloader that keeps a manifest of everything it saved.

- Skips files that already exist (unless `force=True`), so collectors can be re-run.
- Waits `delay_seconds` between requests. Retries with growing pauses (2, 4, 8 … s,
  at most 5 min) on 429 / 5xx / network errors, and on 403: senate.gov's bot
  protection answers 403 to bursts of requests and works again after a pause.
  A 403 that persists through all retries still fails the run.
- Treats 404 and redirects as "not found": some sites (senate.gov) answer a missing
  file with a redirect to an HTML error page, which must never be saved as data.
- Sends the API key as the `X-Api-Key` header (only if given), so it never appears
  in URLs, logs or the manifest.
- Can check a response before saving it (`fetch(..., validate=check)`): some APIs
  (e.g. MediaWiki) answer errors with HTTP 200 and an error message as the body. The
  check raises `InvalidResponse` to reject it (nothing is saved, the run stops with a
  clear error, and the next run simply tries again) or `RetryLater` for temporary
  refusals such as an API rate limit (retried like a 429).
- Writes each file atomically and appends one line per download to
  `manifest.jsonl` in the file's folder: url, file, status, bytes, sha256, retrieved_at.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

MANIFEST = "manifest.jsonl"
RETRY_STATUS = {403, 429, 500, 502, 503, 504}


class NotFound(Exception):
    """The server says the file does not exist (404 or a redirect)."""


class DownloadError(Exception):
    """The download failed after all retries, or with a non-retryable status."""


class InvalidResponse(Exception):
    """Raised by a `validate` check: this HTTP 200 response is not data (don't save it)."""


class RetryLater(InvalidResponse):
    """Raised by a `validate` check: a temporary refusal (e.g. API rate limit); retry."""


Validator = Callable[[httpx.Response], None]


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Downloader:
    def __init__(
        self,
        user_agent: str,
        delay_seconds: float = 0.5,
        api_key: str | None = None,
        max_retries: int = 7,
        backoff_seconds: float = 2.0,
        timeout: float = 60.0,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        headers = {"User-Agent": user_agent}
        if api_key:
            headers["X-Api-Key"] = api_key
        self._client = httpx.Client(
            headers=headers, timeout=timeout, follow_redirects=False, transport=transport
        )
        self._delay = delay_seconds
        self._max_retries = max_retries
        self._backoff = backoff_seconds
        self._sleep = sleep
        self._last_request = 0.0

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Downloader:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def fetch(
        self, url: str, dest: Path, force: bool = False, validate: Validator | None = None
    ) -> bool:
        """Download `url` to `dest`. Returns False if skipped because `dest` exists.

        `validate(response)` runs before anything is written; see the module docstring.
        """
        dest = Path(dest)
        if dest.exists() and not force:
            return False
        response = self._get(url, validate)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(response.content)
        tmp.replace(dest)
        record = {
            "url": url,
            "file": dest.name,
            "status": response.status_code,
            "bytes": len(response.content),
            "sha256": hashlib.sha256(response.content).hexdigest(),
            "retrieved_at": utc_now(),
        }
        with (dest.parent / MANIFEST).open("a") as f:
            f.write(json.dumps(record) + "\n")
        return True

    def _get(self, url: str, validate: Validator | None = None) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            wait = self._delay - (time.monotonic() - self._last_request)
            if wait > 0:
                self._sleep(wait)
            self._last_request = time.monotonic()
            try:
                response = self._client.get(url)
            except httpx.TransportError as e:
                error = f"network error: {e!r}"
            else:
                if response.status_code == 200:
                    try:
                        if validate is not None:
                            validate(response)
                    except RetryLater as e:
                        error = f"temporary refusal: {e}"
                    except InvalidResponse as e:
                        raise DownloadError(f"{url}: rejected response ({e})") from e
                    else:
                        return response
                elif response.status_code == 404 or response.is_redirect:
                    raise NotFound(f"{url} -> {response.status_code}")
                elif response.status_code not in RETRY_STATUS:
                    raise DownloadError(f"{url} -> HTTP {response.status_code}")
                else:
                    error = f"HTTP {response.status_code}"
                    retry_after = response.headers.get("Retry-After", "")
                    if retry_after.isdigit():
                        self._sleep(float(retry_after))
            if attempt < self._max_retries:
                pause = min(self._backoff * 2.0**attempt, 300.0)
                log.warning("%s: %s, retrying in %.0f s", url, error, pause)
                self._sleep(pause)
        raise DownloadError(f"{url}: gave up after {self._max_retries + 1} attempts ({error})")


def read_manifest(folder: Path) -> dict[str, dict]:
    """Latest manifest record per file name in `folder` (later lines win)."""
    records: dict[str, dict] = {}
    path = Path(folder) / MANIFEST
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                record = json.loads(line)
                records[record["file"]] = record
    return records
