"""Shared secret masking for logs, JSONL streams, errors, status files, and audit records."""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

_PATTERNS = (
    re.compile(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/=-]{4,}"),
    re.compile(r"(?i)(\bx-api-key\s*:\s*)[^\s\"'<>]+"),
    re.compile(
        r"(?i)(\b(?:api_key|token|secret|password)\b\s*[\"']?\s*[:=]\s*)"
        r"(?:\"((?:\\.|[^\"\\])*)\"|'((?:\\.|[^'\\])*)'|(?![\\\"'])([^\s,;&\"'<>]+))"
    ),
    re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^/\s@:]+:[^/\s@]+@"),
)

_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(?:^|[_-])(?:api[_-]?key|token|secret|password|passwd|pwd|credential|authorization)$"
    r"|^(?:x-api-key|cookie|set-cookie)$"
)
_TOKEN_COUNT_KEY_RE = re.compile(
    r"(?i)(?:^|[_-])(?:max|min|num|total|input|output|prompt|completion|cache|cached|"
    r"reasoning|pad|stop|eos|bos|special)_?tokens?$|^token_count$"
)
_BEARER_VALUE_RE = re.compile(r"(?i)^\s*Bearer\s+.+")
_MAX_EMBEDDED_JSON_BYTES = 1_048_576
_MAX_EMBEDDED_JSON_DEPTH = 3


def _mask_kv_match(match: re.Match[str]) -> str:
    prefix = match.group(1)
    if match.group(2) is not None:
        return match.group(0) if match.group(2) == "" else f'{prefix}"***"'
    if match.group(3) is not None:
        return match.group(0) if match.group(3) == "" else f"{prefix}'***'"
    return f"{prefix}***"


def _is_sensitive_key(key: str | None) -> bool:
    if not key:
        return False
    if _TOKEN_COUNT_KEY_RE.search(key):
        return False
    return bool(_SENSITIVE_KEY_RE.search(key))


def redact_text(text: str, extra_secrets: Iterable[str] = ()) -> str:
    """Mask common credential forms and explicit secret values."""
    result = str(text)
    for secret in sorted({str(item) for item in extra_secrets if item}, key=len, reverse=True):
        result = result.replace(secret, "***")
    result = _PATTERNS[0].sub(r"\1***", result)
    result = _PATTERNS[1].sub(r"\1***", result)
    result = _PATTERNS[2].sub(_mask_kv_match, result)
    return _PATTERNS[3].sub(r"\1***@", result)


def redact_value(
    value: Any,
    extra_secrets: Iterable[str] = (),
    *,
    parent_key: str | None = None,
    _depth: int = 0,
) -> Any:
    """Recursively redact structured values while preserving non-string types and token counts."""
    secrets = tuple(extra_secrets) if not isinstance(extra_secrets, tuple) else extra_secrets
    if isinstance(value, dict):
        return {
            key: redact_value(item, secrets, parent_key=str(key), _depth=_depth)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item, secrets, parent_key=parent_key, _depth=_depth) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item, secrets, parent_key=parent_key, _depth=_depth) for item in value)
    if not isinstance(value, str):
        return value
    if _is_sensitive_key(parent_key):
        if value == "":
            return ""
        return "Bearer ***" if _BEARER_VALUE_RE.match(value) else "***"
    if _depth < _MAX_EMBEDDED_JSON_DEPTH and len(value) <= _MAX_EMBEDDED_JSON_BYTES:
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except (json.JSONDecodeError, ValueError):
                return redact_text(value, secrets)
            masked = redact_value(parsed, secrets, _depth=_depth + 1)
            return json.dumps(masked, ensure_ascii=False)
    return redact_text(value, secrets)


def redact_jsonl_line(
    raw_line: str,
    extra_secrets: Iterable[str] = (),
) -> tuple[str, dict[str, Any] | None, bool]:
    """Parse and redact one JSONL line once; returns (serialized, dict_payload, malformed)."""
    if not raw_line.strip():
        return raw_line, None, False
    try:
        payload = json.loads(raw_line)
    except (json.JSONDecodeError, ValueError):
        return redact_text(raw_line, extra_secrets), None, True
    safe = redact_value(payload, extra_secrets)
    serialized = json.dumps(safe, ensure_ascii=False, separators=(",", ":"))
    return serialized, safe if isinstance(safe, dict) else None, False
