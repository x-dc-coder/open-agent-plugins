"""Read-only deterministic task status and bounded concurrent wait engine."""

from __future__ import annotations

import ctypes
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from lib.redact import redact_text
from lib.state import derive_terminal_state

STATES = (
    "MISSING", "STARTING", "RUNNING", "STALLED", "DONE_OK", "DONE_ERR",
    "DONE_UNVERIFIED", "MAX_TURNS_REACHED", "PROMPT_ACK_TIMEOUT", "ABORTED_NO_RESULT",
    "THINKING_RUNAWAY",
)
ACTIVE_STATES = {"STARTING", "RUNNING", "STALLED", "THINKING_RUNAWAY"}
TERMINAL_STATES = set(STATES) - ACTIVE_STATES
ANOMALY_STATES = set(STATES) - {"DONE_OK", "STARTING", "RUNNING"}

_LONG_RUNTIME_SECONDS = 1800.0


def _mask(text: str) -> str:
    return redact_text(text)


def parse_names(values: str | Iterable[str]) -> list[str]:
    items = [values] if isinstance(values, str) else values
    names: list[str] = []
    for item in items:
        for name in str(item).split(","):
            name = name.strip()
            if not name:
                continue
            if name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
                raise ValueError(f"非法任务名: {name!r}")
            if name not in names:
                names.append(name)
    if not names:
        raise ValueError("至少需要一个任务名")
    return names


def parse_time(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except ValueError:
        return None


def _safe_nonnegative_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def process_alive(pid: Any) -> bool | None:
    """Probe a PID without spawning a process; None means no usable PID."""
    if isinstance(pid, bool):
        return None
    try:
        numeric = int(pid)
    except (TypeError, ValueError):
        return None
    if numeric <= 0:
        return None
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        # PROCESS_QUERY_LIMITED_INFORMATION; access denied still proves existence.
        handle = kernel32.OpenProcess(0x1000, False, numeric)
        if not handle:
            return ctypes.get_last_error() == 5
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return True
            return exit_code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(numeric, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return None


def _read_status(path: Path) -> dict[str, Any] | None:
    try:
        if path.stat().st_size > 1_048_576:
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _tail_lines(path: Path, lines: int, max_bytes: int = 262_144) -> list[str]:
    """Read only a bounded suffix, including a possible partial first line."""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            data = handle.read(max_bytes)
        return data.decode("utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return []


def _jsonl_result(path: Path) -> dict[str, Any] | None:
    for line in reversed(_tail_lines(path, 120)):
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and value.get("type") == "result":
            return value
    return None


_MAX_TURNS_DEBUG = re.compile(r"(?i)(?:cancellationCategory|stopReason)\s*[=:]\s*\"?max_turns?(?:_reached)?\b")
_ACK_TIMEOUT_DEBUG = re.compile(r"(?i)(?:cancellationCategory\s*[=:]\s*\"?prompt_ack_timeout\b|prompt_ack_timeout\s*:)")
_MAX_TURNS_STDERR = re.compile(r"(?i)\bmax[\s_-]?turns?\s+reached\b")
_INTERNAL_ERROR_PREFIX = re.compile(r"(?i)Error:\s*Internal error:\s*")
_JSON_MESSAGE_FALLBACK = re.compile(r'"message"\s*:\s*"((?:\\.|[^"\\])*)"')
_STDERR_ERROR_LINE = re.compile(
    r"(?i)(?:max_tokens(?:_truncation)?|api\s+error|status\s+[45]\d\d|"
    r"\b(?:400|401|403|404|408|429|500|502|503|504)\b|bad\s+request|"
    r"service\s+unavailable|rate\s+limit|truncat(?:ed|ion)|fatal:|error:|exception:|traceback)"
)


def _extract_json_error_message(text: str) -> str | None:
    """从 JSON 或被脱敏的 JSON 片段中提取错误 message。"""
    decoder = json.JSONDecoder()

    def _message_from_obj(obj: Any) -> str | None:
        if not isinstance(obj, dict):
            return None
        msg = obj.get("message")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
        err = obj.get("error")
        if isinstance(err, dict):
            nested = err.get("message")
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
        elif isinstance(err, str) and err.strip():
            return err.strip()
        return None

    def _decode_snippet(snippet: str) -> str | None:
        try:
            obj, _ = decoder.raw_decode(snippet)
            extracted = _message_from_obj(obj)
            if extracted:
                return extracted
        except json.JSONDecodeError:
            # 盘上 stderr 可能已由 redact_text 脱敏导致局部非标准 JSON，回退提取 message 字段。
            msg_match = _JSON_MESSAGE_FALLBACK.search(snippet)
            if msg_match:
                try:
                    decoded = json.loads(f'"{msg_match.group(1)}"')
                except json.JSONDecodeError:
                    decoded = msg_match.group(1)
                if isinstance(decoded, str) and decoded.strip():
                    return decoded.strip()
        return None

    for match in reversed(list(_INTERNAL_ERROR_PREFIX.finditer(text))):
        tail = text[match.end():]
        brace = tail.find("{")
        if brace != -1:
            extracted = _decode_snippet(tail[brace:])
            if extracted:
                return extracted

    for line in reversed(text.splitlines()):
        brace = line.find("{")
        if brace != -1:
            extracted = _decode_snippet(line[brace:])
            if extracted:
                return extracted
    return None


def parse_stderr_terminal(
    path: str | Path,
    extra_secrets: Iterable[str] = (),
    *,
    max_bytes: int = 32_768,
    max_lines: int = 80,
    carrier: str = "",
) -> tuple[bool, str | None]:
    """有界读取 stderr 尾部并脱敏，识别 max turns 或提取终态错误摘要。"""
    raw_lines = _tail_lines(Path(path), max_lines, max_bytes=max_bytes)
    if not raw_lines:
        return False, None
    raw_text = "\n".join(raw_lines)
    masked_lines = [redact_text(line, extra_secrets) for line in raw_lines]
    non_empty = [line.strip() for line in masked_lines if line.strip()]
    if not non_empty:
        return False, None
    masked_text = "\n".join(non_empty)
    if _MAX_TURNS_STDERR.search(masked_text):
        return True, "Error: max turns reached"

    json_msg = _extract_json_error_message(raw_text)
    if json_msg:
        compact = " ".join(redact_text(json_msg, extra_secrets).split())
        if compact:
            return False, compact[:300]

    if carrier:
        from lib.baselines import load_baselines
        carrier_cfg = load_baselines()["carriers"].get(carrier, {})
        benign_patterns = carrier_cfg.get("benign_stderr_patterns", [])
        if benign_patterns:
            non_empty = [line for line in non_empty if not any(re.search(pattern, line) for pattern in benign_patterns)]
            if not non_empty:
                return False, None
        patterns = carrier_cfg.get("stderr_patterns", [])
        matched = [line for line in non_empty if any(re.search(pattern, line) for pattern in patterns)]
        if any("max" in pattern.lower() and re.search(pattern, masked_text) for pattern in patterns):
            return True, "Error: max turns reached"
        error_lines = [line for line in non_empty if _STDERR_ERROR_LINE.search(line)]
        if matched and not error_lines:
            error_lines = matched
    else:
        error_lines = [line for line in non_empty if _STDERR_ERROR_LINE.search(line)]
    selected = error_lines[-3:] if error_lines else non_empty[-3:]
    summary = " ".join(" | ".join(selected).split())
    summary = redact_text(summary, extra_secrets)[:300]
    return False, summary or None


def _debug_terminal(path: Path) -> tuple[bool, bool, str | None]:
    # Ignore ACP prompt echo lines so user prompts mentioning terminal names do not trigger false positives.
    lines = [line for line in _tail_lines(path, 120) if 'sending "session/prompt"' not in line]
    text = "\n".join(lines)
    max_turns = bool(_MAX_TURNS_DEBUG.search(text))
    ack_timeout = bool(_ACK_TIMEOUT_DEBUG.search(text))
    return max_turns, ack_timeout, text if max_turns or ack_timeout else None


def status_one(
    directory: str | Path,
    name: str,
    stall_seconds: float = 180,
    now: float | None = None,
    thinking_stall_seconds: float = 600.0,
    thinking_stall_chunks: int = 100000,
    log_bytes_limit: int = 268435456,
) -> dict[str, Any]:
    if stall_seconds <= 0:
        raise ValueError("stall_seconds 必须为正数")
    if thinking_stall_seconds <= 0:
        raise ValueError("thinking_stall_seconds 必须为正数")
    if thinking_stall_chunks <= 0:
        raise ValueError("thinking_stall_chunks 必须为正数")
    if log_bytes_limit <= 0:
        raise ValueError("log_bytes_limit 必须为正数")
    root = Path(directory)
    jsonl = root / f"{name}.jsonl"
    debug = root / f"{name}.debug.log"
    stderr = root / f"{name}.jsonl.stderr.log"
    status_path = root / f"{name}.jsonl.status.json"
    status = _read_status(status_path)
    try:
        jsonl_stat = jsonl.stat()
    except OSError:
        jsonl_stat = None
    try:
        debug_stat = debug.stat()
    except OSError:
        debug_stat = None
    try:
        stderr_stat = stderr.stat()
    except OSError:
        stderr_stat = None
    current = time.time() if now is None else now
    mtimes = [item.st_mtime for item in (jsonl_stat, debug_stat) if item is not None]
    new_sidecar = bool(status and "last_heartbeat_at" in status)
    heartbeat_idle: int | None = None
    if new_sidecar:
        progress = parse_time(status.get("last_progress_at"))
        idle = max(0, int(current - progress)) if progress is not None else -1
        heartbeat_times = list(mtimes)
        heartbeat = parse_time(status.get("last_heartbeat_at"))
        if heartbeat is not None:
            heartbeat_times.append(heartbeat)
        latest = max(heartbeat_times) if heartbeat_times else None
        heartbeat_idle = max(0, int(current - latest)) if latest is not None else -1
    else:
        timestamps = list(mtimes)
        if status:
            progress = parse_time(status.get("last_progress_at"))
            if progress is not None:
                timestamps.append(progress)
        latest = max(timestamps) if timestamps else None
        idle = max(0, int(current - latest)) if latest is not None else -1
    result = _jsonl_result(jsonl) if status is None else None
    max_turns = bool(status and status.get("max_turns_reached"))
    ack_timeout = bool(status and status.get("prompt_ack_timeout"))
    if result:
        max_turns = max_turns or result.get("subtype") == "max_turns"
    if not max_turns and not ack_timeout and debug_stat:
        debug_max, debug_ack, _ = _debug_terminal(debug)
        max_turns, ack_timeout = debug_max, debug_ack
    has_result = bool(status.get("has_result")) if status else bool(result)
    is_error = bool(status.get("is_error")) if status else bool(result and result.get("is_error"))
    exited = bool(status.get("exited")) if status else False
    child_pid = status.get("pid") if status else None
    wrapper_pid = status.get("wrapper_pid") if status else None
    alive = process_alive(child_pid if child_pid else wrapper_pid)
    if alive is False:
        exited = True

    stderr_error: str | None = None
    if exited and not has_result and not (status and status.get("timed_out")) and stderr_stat and stderr_stat.st_size > 0:
        stderr_max_turns, stderr_error = parse_stderr_terminal(stderr, carrier=status.get("carrier", "") if status else "")
        if stderr_max_turns:
            max_turns = True

    derived_state = status.get("derived_state") if status else None
    blocked_terminated = bool(status and status.get("blocked_terminated"))
    raw_exit_code = (status.get("carrier_exit_code") if status and status.get("carrier_exit_code") is not None else status.get("exit_code")) if status else None
    nonzero_exit = isinstance(raw_exit_code, int) and not isinstance(raw_exit_code, bool) and raw_exit_code != 0
    finished = exited or alive is not True

    terminal, _updates = derive_terminal_state({
        "timed_out": bool(status and status.get("timed_out")),
        "execution_failed": bool(status and status.get("execution_failed")),
        "max_turns_reached": max_turns, "prompt_ack_timeout": ack_timeout,
        "recorded_state": derived_state, "process_exited": exited,
        "has_result": has_result, "is_error": is_error,
        "blocked_terminated": blocked_terminated, "raw_exit_code": raw_exit_code,
        "event_count": int(status.get("event_count", 0)) if status else 0,
    })
    thinking = status.get("thinking") if status and isinstance(status.get("thinking"), dict) else {}
    thinking_since = parse_time(thinking.get("since_at"))
    if thinking_since is not None:
        thinking_seconds = max(0, int(current - thinking_since))
    else:
        try:
            thinking_seconds = max(0, int(thinking.get("current_seconds", 0)))
        except (TypeError, ValueError):
            thinking_seconds = 0
    try:
        thinking_chunks = max(0, int(thinking.get("current_chunks", 0)))
        thinking_max_seconds = max(0, int(thinking.get("max_seconds", 0)))
    except (TypeError, ValueError):
        thinking_chunks = thinking_max_seconds = 0
    heartbeat_ok = (
        heartbeat_idle is not None and 0 <= heartbeat_idle < stall_seconds
        if new_sidecar else idle >= 0 and idle < stall_seconds
    )
    state = terminal
    if state is None:
        if idle == -1 and status is None:
            state = "MISSING"
        elif new_sidecar and heartbeat_idle is not None and heartbeat_idle >= stall_seconds:
            state = "STALLED"
        elif idle == -1 or (jsonl_stat is None and debug_stat is None):
            state = "STARTING" if idle < stall_seconds else "STALLED"
        elif not exited and heartbeat_ok and (
            thinking_seconds >= thinking_stall_seconds or thinking_chunks >= thinking_stall_chunks
        ):
            state = "THINKING_RUNAWAY"
        elif new_sidecar and not exited and heartbeat_ok and thinking_since is not None:
            state = "RUNNING"
        elif idle >= stall_seconds:
            state = "STALLED"
        else:
            state = "RUNNING"
    raw_log_bytes = status.get("log_bytes") if status and isinstance(status.get("log_bytes"), dict) else {}
    log_bytes = {
        "jsonl": max(jsonl_stat.st_size if jsonl_stat else 0, _safe_nonnegative_int(raw_log_bytes.get("jsonl"))),
        "stderr": max(stderr_stat.st_size if stderr_stat else 0, _safe_nonnegative_int(raw_log_bytes.get("stderr"))),
    }
    started_at = parse_time(status.get("started_at")) if status else None
    runtime_seconds = max(0, int(current - started_at)) if started_at is not None else 0
    alerts: list[str] = []
    if state == "THINKING_RUNAWAY" or (
        state in ACTIVE_STATES and not exited and heartbeat_ok and thinking_max_seconds >= thinking_stall_seconds
    ):
        alerts.append("THINKING_RUNAWAY")
    # 高水位证据留存：软超时只告警不杀进程，终态后仍保留该标记供区分一次告警与硬超时。
    if status and status.get("soft_timeout_warned"):
        alerts.append("SOFT_TIMEOUT")
    if sum(log_bytes.values()) > log_bytes_limit:
        alerts.append("LOG_BLOAT")
    if runtime_seconds >= _LONG_RUNTIME_SECONDS:
        alerts.append("LONG_RUNTIME")
    error = status.get("last_error") if status else None
    if not isinstance(error, str) or not error.strip():
        error = stderr_error
    if error:
        error = _mask(error)[:300]
    row = {
        "name": name,
        "state": state,
        "terminal": state in TERMINAL_STATES,
        "anomaly": state in ANOMALY_STATES or "THINKING_RUNAWAY" in alerts
        or "SOFT_TIMEOUT" in alerts or "LOG_BLOAT" in alerts,
        "idle_seconds": idle,
        "alerts": alerts,
        "jsonl_bytes": jsonl_stat.st_size if jsonl_stat else 0,
        "debug_bytes": debug_stat.st_size if debug_stat else 0,
        "thinking": thinking,
        "log_bytes": log_bytes,
        "runtime_seconds": runtime_seconds,
        "last_progress_at": status.get("last_progress_at") if status else None,
        "latest_activity_at": datetime.fromtimestamp(latest, timezone.utc).isoformat() if latest is not None else None,
        "pid_alive": alive,
        "session_id": status.get("session_id") if status else result.get("session_id") if result else None,
        "last_error": error,
        "status_path": str(status_path),
        "jsonl_path": str(jsonl),
        "debug_path": str(debug),
    }
    if new_sidecar:
        row["heartbeat_idle_seconds"] = heartbeat_idle
        row["last_heartbeat_at"] = status.get("last_heartbeat_at")
    return row


def snapshot(
    directory: str | Path,
    names: str | Iterable[str],
    stall_seconds: float = 180,
    *,
    thinking_stall_seconds: float = 600.0,
    thinking_stall_chunks: int = 100000,
    log_bytes_limit: int = 268435456,
) -> list[dict[str, Any]]:
    return [
        status_one(
            directory,
            name,
            stall_seconds,
            thinking_stall_seconds=thinking_stall_seconds,
            thinking_stall_chunks=thinking_stall_chunks,
            log_bytes_limit=log_bytes_limit,
        )
        for name in parse_names(names)
    ]


def bounded_tails(directory: str | Path, names: Iterable[str], tail_lines: int = 20) -> dict[str, list[str]]:
    if tail_lines <= 0:
        return {}
    root = Path(directory)
    result: dict[str, list[str]] = {}
    for name in names:
        lines: list[str] = []
        stderr_path = root / f"{name}.jsonl.stderr.log"
        if not stderr_path.exists():
            legacy_stderr = root / f"{name}.stderr.log"
            if legacy_stderr.exists():
                stderr_path = legacy_stderr
        for path in (root / f"{name}.debug.log", stderr_path):
            for line in _tail_lines(path, tail_lines):
                masked = _mask(line)
                lines.append(masked[:500])
        result[name] = lines[-tail_lines:]
    return result


def wait_for_tasks(
    directory: str | Path,
    names: str | Iterable[str],
    *,
    poll_seconds: float = 5,
    stall_seconds: float = 180,
    max_wait_seconds: float = 1800,
    tail_lines: int = 20,
    thinking_stall_seconds: float = 600.0,
    thinking_stall_chunks: int = 100000,
    log_bytes_limit: int = 268435456,
    sleeper=time.sleep,
    clock=time.monotonic,
) -> tuple[dict[str, Any], int]:
    """Wait concurrently; never writes, networks, signals, or kills tasks."""
    if poll_seconds <= 0 or max_wait_seconds < 0 or tail_lines < 0:
        raise ValueError("poll_seconds 必须为正数，max_wait_seconds/tail_lines 不得为负")
    task_names = parse_names(names)
    started = clock()
    while True:
        tasks = snapshot(
            directory,
            task_names,
            stall_seconds,
            thinking_stall_seconds=thinking_stall_seconds,
            thinking_stall_chunks=thinking_stall_chunks,
            log_bytes_limit=log_bytes_limit,
        )
        remaining = [row["name"] for row in tasks if not row["terminal"]]
        anomalies = [row["name"] for row in tasks if row["anomaly"]]
        elapsed = clock() - started
        if not remaining:
            reason, code = "ALL_TERMINAL", 0
            break
        if anomalies:
            reason, code = "PARTIAL_ANOMALY", 3
            break
        if elapsed >= max_wait_seconds:
            reason, code = "TIMEOUT", 4
            break
        sleeper(min(poll_seconds, max(0.001, max_wait_seconds - elapsed)))
    payload = {
        "exit_reason": reason,
        "elapsed_seconds": round(clock() - started, 3),
        "tasks": tasks,
        "remaining_active": remaining,
        "anomalies": anomalies,
        "log_tails": bounded_tails(directory, remaining + anomalies, tail_lines),
    }
    return payload, code


def discover_names(directory: str | Path) -> list[str]:
    root = Path(directory)
    if not root.is_dir():
        return []
    return sorted({path.name[:-len(".jsonl.status.json")] for path in root.glob("*.jsonl.status.json")})
