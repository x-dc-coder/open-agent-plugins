"""Single terminal-state decision and incremental JSONL accumulator."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any


def derive_terminal_state(spec: Any) -> tuple[str | None, dict[str, Any]]:
    """Resolve terminal precedence once; an empty update means terminal or active."""
    get = spec.get
    if get("timed_out"):
        return "ABORTED_NO_RESULT", {"aborted_without_result": True}
    if get("execution_failed"):
        return "ABORTED_NO_RESULT", {"aborted_without_result": True}
    if get("max_turns_reached"):
        return "MAX_TURNS_REACHED", {}
    if get("prompt_ack_timeout"):
        return "PROMPT_ACK_TIMEOUT", {}
    exited = bool(get("process_exited"))
    recorded = get("recorded_state")
    if exited and recorded == "DONE_ERR":
        return "DONE_ERR", {}
    if get("has_result"):
        if get("is_error") or get("blocked_terminated") or get("raw_exit_code") not in (None, 0):
            return "DONE_ERR", {}
        if not exited:
            return None, {}
        return "DONE_OK", {}
    if not exited:
        return None, {}
    if (get("raw_exit_code") == 0 and int(get("event_count") or 0) > 0) or recorded == "DONE_UNVERIFIED":
        return "DONE_UNVERIFIED", {"needs_verifier": True}
    return "ABORTED_NO_RESULT", {"aborted_without_result": True}


def initial_sidecar(plan: Any, paths: dict[str, str] | None = None, **overrides: Any) -> dict[str, Any]:
    root = str(plan.out_dir).rstrip("/\\")
    derived = paths or {
        "jsonl_path": root + f"/{plan.slug}.jsonl",
        "debug_path": root + f"/{plan.slug}.debug.log",
        "status_path": root + f"/{plan.slug}.jsonl.status.json",
    }
    now = datetime.now(timezone.utc).isoformat()
    status: dict[str, Any] = {
        "schema_version": 2, "carrier": plan.carrier, "model": plan.model,
        "session_id": None, "started_at": now, "last_event_at": now,
        "last_progress_at": now, "exited": True, "exited_at": now,
        "event_count": 0, "malformed_lines": 0, "assistant_turn_count": 0, "has_result": False,
        "is_error": False, "result_subtype": None, "num_turns": None,
        "duration_ms": None, "max_turns_reached": False,
        "prompt_ack_timeout": False, "permission_error": False,
        "blocked_terminated": False, "last_error": None,
        "aborted_without_result": False, "needs_verifier": False,
        "derived_state": "STARTING", "carrier_exit_code": None,
        "carrier_version": None, "drift_status": "unknown", "drift_overridden": False,
        **derived, **overrides,
    }
    return status


class StreamAccumulator:
    """Consume each JSONL line once and merge normalized fields into a sidecar."""

    def __init__(self, driver: Any):
        self.driver = driver
        self.max_turn: int | None = None
        self.text_deltas: list[str] = []
        self.text_preview = ""
        self.authoritative_preview = False

    def consume(self, raw: str) -> dict[str, Any]:
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return {"_malformed": True}
        return self.consume_payload(payload)

    def record_malformed(self, status: dict[str, Any]) -> None:
        status["malformed_lines"] = int(status.get("malformed_lines", 0)) + 1

    def consume_payload(self, payload: Any) -> dict[str, Any]:
        return self.driver.normalize_event(payload) if isinstance(payload, dict) else {}

    def apply(self, status: dict[str, Any], event: dict[str, Any] | None = None) -> None:
        if event is not None and event.get("_malformed"):
            self.record_malformed(status)
            return
        if event is not None:
            is_result = bool(event.get("has_result"))
            checker = getattr(self.driver, "is_result_event", None)
            if not is_result and callable(checker):
                is_result = checker(event.get("event_type"))
            if is_result:
                event = {**event, "has_result": True}
            status["event_count"] = int(status.get("event_count", 0)) + 1
            for key in ("session_id", "model"):
                if event.get(key):
                    status[key] = event[key]
            if event.get("assistant_turn"):
                status["assistant_turn_count"] = int(status.get("assistant_turn_count", 0)) + 1
            turn = event.get("turn")
            if isinstance(turn, int) and not isinstance(turn, bool) and turn > 0:
                self.max_turn = max(self.max_turn or 0, turn)
            if event.get("text_delta"):
                delta = str(event["text_delta"])
                remaining = max(0, 500 - len(self.text_preview))
                if remaining:
                    self.text_deltas.append(delta[:remaining])
                    self.text_preview += delta[:remaining]
            if event.get("assistant_text"):
                self.authoritative_preview = True
                status["result_preview"] = str(event["assistant_text"])[:500]
            if event.get("has_result"):
                status["has_result"] = True
                for key in ("is_error", "duration_ms", "max_turns_reached", "outcome"):
                    if key in event:
                        status[key] = event[key]
                status["result_subtype"] = event.get("subtype")
                status["num_turns"] = event.get("num_turns")
                if event.get("result_text"):
                    self.authoritative_preview = True
                    status["result_text"] = str(event["result_text"])
                    status["result_preview"] = str(event["result_text"])[:500]
            for key in ("max_turns_reached", "permission_error", "blocked_terminated"):
                if event.get(key):
                    status[key] = event[key]
            if event.get("error_text"):
                status["last_error"] = str(event["error_text"])[:300]
        if status.get("num_turns") is None:
            if self.max_turn is not None:
                status["num_turns"] = self.max_turn
            elif status.get("assistant_turn_count", 0) > 0:
                status["num_turns"] = status["assistant_turn_count"]
        if not self.authoritative_preview and self.text_preview:
            status["result_preview"] = self.text_preview
