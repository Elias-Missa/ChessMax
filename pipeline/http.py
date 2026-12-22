"""One polite GET for the public chess sites: a timeout, and patient retries."""

from __future__ import annotations

import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping

logger = logging.getLogger("pipeline.http")

TIMEOUT_S = 30.0
RETRIES = 4
#: Both sites ask callers who hit the limit to wait a minute.
MAX_WAIT_S = 60.0
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


def get_text(
    url: str,
    headers: Mapping[str, str],
    *,
    timeout: float = TIMEOUT_S,
    retries: int = RETRIES,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Fetch ``url``. Raises ``HTTPError`` or ``OSError`` when it stays broken."""

    for attempt in range(retries):
        try:
            request = urllib.request.Request(url, headers=dict(headers))
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            if exc.code not in _RETRY_STATUS or attempt == retries - 1:
                raise
            wait = _wait(exc, attempt)
        except OSError:  # timeouts, resets, DNS
            if attempt == retries - 1:
                raise
            wait = 2.0 ** attempt
        logger.info("retrying in %.0f s", wait)
        sleep(wait)
    raise AssertionError("unreachable")


def _wait(exc: urllib.error.HTTPError, attempt: int) -> float:
    asked = (exc.headers or {}).get("Retry-After")
    if asked and asked.isdigit():
        return min(float(asked), MAX_WAIT_S)
    return MAX_WAIT_S if exc.code == 429 and attempt > 0 else 2.0 ** (attempt + 1)


__all__ = ["get_text"]
