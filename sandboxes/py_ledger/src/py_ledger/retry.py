"""py_ledger retry and outbound HTTP helper."""

from __future__ import annotations

from .config import RETRY_MAX_ATTEMPTS


def fetch_with_retry(transport, url: str, *, headers: dict[str, str] | None = None, attempts: int = RETRY_MAX_ATTEMPTS):
    """Execute transport(url, headers=...) with configured retry policy."""
    last_exc = None
    for _ in range(max(1, attempts)):
        try:
            return transport(url, headers=headers or {})
        except ConnectionError as exc:
            last_exc = exc
    raise last_exc  # type: ignore[misc]
