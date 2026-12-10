"""py_ledger billing router and envelope formatters."""

from __future__ import annotations

from .config import HMAC_HEADER


def normalize_account_id(raw: str) -> str:
    """Normalize external account identifier."""
    return raw.strip()


def format_error(code: str, message: str) -> dict[str, object]:
    """Return API error payload."""
    return {"error": {"code": code, "message": message}}


def verify_signature_header(headers: dict[str, str]) -> bool:
    """Check presence of active signing header."""
    return bool(headers.get(HMAC_HEADER))
