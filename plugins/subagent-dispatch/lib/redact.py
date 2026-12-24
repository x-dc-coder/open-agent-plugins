"""Shared secret masking for logs, errors, status files, and audit records."""

from __future__ import annotations

import re
from typing import Iterable

_PATTERNS = (
    re.compile(r"(?i)(\bBearer\s+)[^\s\"'<>]+"),
    re.compile(r"(?i)(\bx-api-key\s*:\s*)[^\s\"'<>]+"),
    re.compile(r"(?i)(\b(?:api_key|token|secret|password)\b\s*[\"']?\s*[:=]\s*)(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s,;&\"'<>]+)"),
    re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^/\s@:]+:[^/\s@]+@"),
)


def redact_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Mask common credential forms and explicit secret values."""
    result = str(text)
    for secret in sorted({str(item) for item in extra_secrets if item}, key=len, reverse=True):
        result = result.replace(secret, "***")
    result = _PATTERNS[0].sub(r"\1***", result)
    result = _PATTERNS[1].sub(r"\1***", result)
    result = _PATTERNS[2].sub(r"\1***", result)
    return _PATTERNS[3].sub(r"\1***@", result)
