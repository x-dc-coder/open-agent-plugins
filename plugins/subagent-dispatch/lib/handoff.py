"""Strict, bounded schemas and atomic persistence for structured handoffs."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from lib.fs import atomic_replace

SCHEMA_VERSION = 1
MAX_JSON_BYTES = 1_048_576
MAX_TEXT = 4_000
KINDS = (
    "review_findings",
    "blue_verdict",
    "verifier_receipt",
    "failure_handoff_brief",
)
SEVERITIES = {"critical", "high", "medium", "low", "info"}
VERDICT_STATUSES = {"CONFIRMED", "REFUTED", "NEEDS_EVIDENCE"}
CHECK_STATUSES = {"PASS", "FAIL", "SKIPPED"}
FORBIDDEN_KEYS = {
    "raw_log", "raw_logs", "debug_log", "thinking", "reasoning_chain",
    "thought_chain", "guess_chain", "unstructured_thoughts", "chain_of_thought",
}


class HandoffError(ValueError):
    """A handoff violates the bounded structured contract."""


def _fail(path: str, message: str) -> None:
    raise HandoffError(f"{path}: {message}")


def _object(value: Any, path: str, allowed: set[str], required: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(path, "必须是对象")
    unknown = set(value) - allowed
    forbidden = set(value) & FORBIDDEN_KEYS
    if forbidden:
        _fail(path, "禁止携带原始日志或无结构猜测链字段: " + ", ".join(sorted(forbidden)))
    if unknown:
        _fail(path, "存在未定义字段: " + ", ".join(sorted(unknown)))
    missing = (required or allowed) - set(value)
    if missing:
        _fail(path, "缺少必填字段: " + ", ".join(sorted(missing)))
    return value


def _text(value: Any, path: str, *, nonempty: bool = True) -> str:
    if not isinstance(value, str):
        _fail(path, "必须是字符串")
    if nonempty and not value.strip():
        _fail(path, "不得为空")
    if len(value) > MAX_TEXT or "\x00" in value:
        _fail(path, f"文本长度不得超过 {MAX_TEXT} 且不得包含 NUL")
    return value


def _strings(value: Any, path: str, *, nonempty: bool = True) -> list[str]:
    if not isinstance(value, list) or (nonempty and not value):
        _fail(path, "必须是非空字符串数组" if nonempty else "必须是字符串数组")
    return [_text(item, f"{path}[{index}]") for index, item in enumerate(value)]


def _list(value: Any, path: str, *, nonempty: bool = True) -> list[Any]:
    if not isinstance(value, list) or (nonempty and not value):
        _fail(path, "必须是非空数组" if nonempty else "必须是数组")
    if len(value) > 200:
        _fail(path, "条目数不得超过 200")
    return value


def _anchor(value: Any, path: str) -> str:
    text = _text(value, path)
    if not (re.search(r"(?:^|[\s(])[^\s:()]+:\d+(?::\d+)?(?:\)|$|[\s,])", text)
            or re.search(r"[^\s]+#L\d+(?:-L\d+)?", text)
            or re.search(r"(?:^|[\s(])[^\s()]+\s+[‹“\"][^\n]{1,160}[”\"›](?:\)|$|[\s,])", text)):
        _fail(path, "必须包含 file:line、#Lline 或可定位的文本证据锚点")
    return text


def _evidence(value: Any, path: str) -> list[str]:
    return [_anchor(item, f"{path}[{index}]") for index, item in enumerate(_list(value, path))]


def _evidence_paths(value: Any, path: str) -> list[str]:
    if not isinstance(value, list) or not value:
        _fail(path, "必须是非空证据或日志路径数组")
    return [_text(item, f"{path}[{index}]") for index, item in enumerate(value)]


def validate_handoff(data: Any, kind: str | None = None) -> dict[str, Any]:
    """Validate one of the four contracts; unknown keys and long logs are rejected."""
    if not isinstance(data, dict):
        raise HandoffError("交接契约顶层必须是对象")
    actual_kind = kind or data.get("kind")
    if actual_kind not in KINDS:
        raise HandoffError("kind 必须是: " + ", ".join(KINDS))
    common = {"schema_version", "kind", "task_id", "created_at"}
    required_extra = (
        {"findings"} if actual_kind == "review_findings" else
        {"verdicts"} if actual_kind == "blue_verdict" else
        {"checks", "status", "evidence_paths", "hallucinations", "scope_violations"}
        if actual_kind == "verifier_receipt" else
        {"verified_facts", "eliminated_hypotheses", "unresolved_contradiction"}
    )
    required = common | required_extra
    optional = {"summary", "status"} if actual_kind in {"review_findings", "blue_verdict"} else {"summary"}
    _object(data, "$", required | optional, required)
    if data["schema_version"] != SCHEMA_VERSION or isinstance(data["schema_version"], bool):
        _fail("$.schema_version", "必须为 1")
    _text(data["task_id"], "$.task_id")
    _text(data["created_at"], "$.created_at")

    if actual_kind == "review_findings":
        if "summary" in data:
            _text(data["summary"], "$.summary", nonempty=False)
        for index, raw in enumerate(_list(data["findings"], "$.findings", nonempty=False)):
            path = f"$.findings[{index}]"
            item = _object(raw, path, {"id", "severity", "description", "evidence", "recommendation"},
                           {"id", "severity", "description", "evidence"})
            _text(item["id"], path + ".id")
            if item["severity"] not in SEVERITIES:
                _fail(path + ".severity", "必须是 " + ", ".join(sorted(SEVERITIES)))
            _text(item["description"], path + ".description")
            _evidence(item["evidence"], path + ".evidence")
            if "recommendation" in item:
                _text(item["recommendation"], path + ".recommendation")
    elif actual_kind == "blue_verdict":
        if "summary" in data:
            _text(data["summary"], "$.summary", nonempty=False)
        for index, raw in enumerate(_list(data["verdicts"], "$.verdicts")):
            path = f"$.verdicts[{index}]"
            item = _object(raw, path, {"claim_id", "claim", "status", "evidence", "counter_evidence"},
                           {"claim_id", "claim", "status", "evidence"})
            _text(item["claim_id"], path + ".claim_id")
            _text(item["claim"], path + ".claim")
            if item["status"] not in VERDICT_STATUSES:
                _fail(path + ".status", "必须是 CONFIRMED / REFUTED / NEEDS_EVIDENCE")
            _evidence(item["evidence"], path + ".evidence")
            if "counter_evidence" in item:
                _evidence(item["counter_evidence"], path + ".counter_evidence")
    elif actual_kind == "verifier_receipt":
        if "summary" in data:
            _text(data["summary"], "$.summary", nonempty=False)
        if data["status"] not in {"PASS", "FAIL", "INCONCLUSIVE"}:
            _fail("$.status", "必须是 PASS / FAIL / INCONCLUSIVE")
        for index, raw in enumerate(_list(data["checks"], "$.checks")):
            path = f"$.checks[{index}]"
            item = _object(raw, path, {"id", "status", "evidence"}, {"id", "status", "evidence"})
            _text(item["id"], path + ".id")
            if item["status"] not in CHECK_STATUSES:
                _fail(path + ".status", "必须是 PASS / FAIL / SKIPPED")
            _evidence(item["evidence"], path + ".evidence")
        _evidence_paths(data["evidence_paths"], "$.evidence_paths")
        _strings(data["hallucinations"], "$.hallucinations", nonempty=False)
        _strings(data["scope_violations"], "$.scope_violations", nonempty=False)
    else:
        if "summary" in data:
            _text(data["summary"], "$.summary", nonempty=False)
        for index, raw in enumerate(_list(data["verified_facts"], "$.verified_facts")):
            path = f"$.verified_facts[{index}]"
            item = _object(raw, path, {"fact", "reproduction"}, {"fact", "reproduction"})
            _text(item["fact"], path + ".fact")
            _strings(item["reproduction"], path + ".reproduction")
        for index, raw in enumerate(_list(data["eliminated_hypotheses"], "$.eliminated_hypotheses")):
            path = f"$.eliminated_hypotheses[{index}]"
            item = _object(raw, path, {"hypothesis", "failure_evidence"}, {"hypothesis", "failure_evidence"})
            _text(item["hypothesis"], path + ".hypothesis")
            _evidence(item["failure_evidence"], path + ".failure_evidence")
        _text(data["unresolved_contradiction"], "$.unresolved_contradiction")
    return data


def load_handoff(path: str | Path, kind: str | None = None) -> dict[str, Any]:
    source = Path(path)
    try:
        raw = source.read_bytes()
    except OSError as exc:
        raise HandoffError(f"无法读取 {source}: {exc}") from exc
    if len(raw) > MAX_JSON_BYTES:
        raise HandoffError(f"{source}: 文件超过 {MAX_JSON_BYTES} 字节大小上限")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise HandoffError(f"{source}: 不是合法 UTF-8 JSON: {exc}") from exc
    return validate_handoff(data, kind)


def atomic_write_handoff(data: Any, destination: str | Path, kind: str | None = None) -> Path:
    """Validate, fsync a same-directory temporary file, then atomically replace."""
    import tempfile
    validate_handoff(data, kind)
    target = Path(destination)
    if ".work" not in target.parts:
        raise HandoffError("交接产物必须写入受控 .work/ 目录")
    payload = (json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    if len(payload) > MAX_JSON_BYTES:
        raise HandoffError("序列化结果超过大小上限")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False) as handle:
            temp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        validate_handoff(json.loads(temp_path.read_text(encoding="utf-8")), kind)
        atomic_replace(temp_path, target)
        return target
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
