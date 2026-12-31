"""Extract a final carrier result into a metadata-bearing Markdown report."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from lib.config import ConfigError, load_config
from lib.drivers import ExecutionPlan, get_driver
from lib.redact import redact_text
from lib.skills import atomic_write_text


class ExtractError(RuntimeError):
    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


def _infer_carrier(payloads: list[dict[str, Any]]) -> tuple[str, str]:
    if any(item.get("type") in {"message_end", "agent_end"} for item in payloads):
        return "step", "step-events"
    if any(
        item.get("type") in {"text_delta", "thinking_delta", "turn_complete"}
        or (item.get("type") == "result" and isinstance(item.get("outcome"), dict))
        for item in payloads
    ):
        return "tianshu", "tianshu-events"
    if any("structured_output" in item for item in payloads):
        return "grok", "grok-structured-output"
    return "claude", "generic-result"


def _format_outcome(outcome: dict[str, Any]) -> str:
    status = str(outcome.get("status") or "unknown")
    parts: list[str] = []
    if outcome.get("verification"):
        parts.append(f"verification={outcome['verification']}")
    if any(key in outcome for key in ("completedTools", "failedTools", "partialTools")):
        parts.append(
            f"tools={outcome.get('completedTools', 0)}ok/"
            f"{outcome.get('failedTools', 0)}fail/"
            f"{outcome.get('partialTools', 0)}partial"
        )
    if outcome.get("reason"):
        parts.append(f"reason={outcome['reason']}")
    return f"{status} ({', '.join(parts)})" if parts else status


def extract(jsonl_path: str | Path | None = None, *, directory: str | Path | None = None, slug: str = "", out: str | Path | None = None) -> dict[str, Any]:
    if jsonl_path:
        source = Path(jsonl_path)
    elif directory and slug:
        source = Path(directory) / f"{slug}.jsonl"
    else:
        raise ExtractError("必须提供 --jsonl 或 --dir 与 --slug", 2)
    if not source.is_file():
        raise ExtractError(f"JSONL 不存在: {source}", 2)
    status_path = source.with_name(source.name + ".status.json")
    status: dict[str, Any] = {}
    if status_path.is_file():
        try:
            status = json.loads(status_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            status = {}
    carrier = status.get("carrier", "")
    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    payloads: list[dict[str, Any]] = []
    for line in lines:
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            payloads.append(payload)
    inference_basis = "sidecar"
    if carrier not in {"grok", "claude", "step", "tianshu"}:
        carrier, inference_basis = _infer_carrier(payloads)
    plan = ExecutionPlan(carrier=carrier, mode="A1" if carrier != "tianshu" else "B2", slug=source.name.removesuffix(".jsonl"), out_dir=str(source.parent), model=status.get("model", "unknown"), prompt_text="(extract)")
    driver = get_driver(carrier)
    normalized = driver.derive_status(plan, lines, exit_code=status.get("exit_code"))
    result_text = ""
    assistant_text = ""
    text_deltas: list[str] = []
    for payload in payloads:
        event = driver.normalize_event(payload)
        if event.get("result_text"):
            result_text = str(event["result_text"])
        if event.get("assistant_text"):
            assistant_text = str(event["assistant_text"])
        if event.get("text_delta"):
            text_deltas.append(str(event["text_delta"]))
    has_result_text = bool(normalized.get("has_result") and result_text.strip())
    if not has_result_text:
        result_text = assistant_text or "".join(text_deltas)
    state = normalized["derived_state"]
    if not normalized.get("has_result") and result_text.strip():
        state = "INCOMPLETE_ASSISTANT_FALLBACK"
    if not isinstance(result_text, str) or not result_text.strip():
        raise ExtractError("未找到有效 result 或 assistant 文本", 3)
    session_id = normalized.get("session_id") or status.get("session_id") or "unknown"
    duration = normalized.get("duration_ms") or status.get("duration_ms") or 0
    outcome = normalized.get("outcome") if isinstance(normalized.get("outcome"), dict) else (
        status.get("outcome") if isinstance(status.get("outcome"), dict) else None
    )
    outcome_line = f"- Outcome: {_format_outcome(outcome)}\n" if outcome else ""
    report = (
        f"# Subagent Dispatch Result\n\n"
        f"- Model: {normalized.get('model', 'unknown')}\n"
        f"- ModelId: {status.get('model_id', 'unknown')}\n"
        f"- Carrier: {carrier}\n"
        f"- SessionId: {session_id}\n"
        f"- State: {state}\n"
        f"{outcome_line}"
        f"- DurationSec: {duration / 1000:.3f}\n"
        f"- NumTurns: {normalized.get('num_turns')}\n\n"
        f"---\n\n{result_text.strip()}\n"
    )
    destination = Path(out) if out else source.with_name(source.name.removesuffix(".jsonl") + ".result.md")
    secrets: list[str] = []
    try:
        secrets = load_config().secrets
    except (ConfigError, OSError, ValueError):
        pass
    atomic_write_text(destination, redact_text(report, secrets))
    summary: dict[str, Any] = {
        "carrier": carrier,
        "carrier_inference_basis": inference_basis,
        "state": state,
        "result_path": str(destination),
        "session_id": session_id,
        "num_turns": normalized.get("num_turns"),
    }
    if outcome:
        summary["outcome"] = outcome
    return summary
