"""Cross-carrier execution entry with status sidecars, timeouts, and audit history."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib.config import Config, ConfigError, load_config, resolve_model_harness
from lib.drivers import DependencyError, DriverError, ExecutionPlan, command_line, get_driver, resolve_executable
from lib.extract import extract
from lib.monitor import parse_stderr_terminal, process_alive
from lib.redact import redact_text
from lib.skills import atomic_write_text, merge_skills_into_prompt, resolve_skills


class RunnerError(RuntimeError):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, dict):
        return {key: _safe(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_safe(item, secrets) for item in value]
    return redact_text(value, secrets) if isinstance(value, str) else value


def write_status(path: Path, status: dict[str, Any], secrets: list[str]) -> None:
    payload = json.dumps(_safe(status, secrets), ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    atomic_write_text(path, payload)


def _empty_thinking() -> dict[str, Any]:
    return {
        "current_seconds": 0,
        "current_chunks": 0,
        "max_seconds": 0,
        "max_chunks": 0,
        "total_seconds": 0,
        "total_chunks": 0,
        "segments": 0,
        "since_at": None,
    }


def _refresh_thinking(status: dict[str, Any], now: float | None = None) -> None:
    thinking = status.setdefault("thinking", _empty_thinking())
    since_at = thinking.get("since_at")
    if not since_at:
        return
    try:
        started = datetime.fromisoformat(str(since_at).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return
    current = time.time() if now is None else now
    elapsed = max(0, int(current - started))
    previous = int(thinking.get("current_seconds", 0))
    thinking["current_seconds"] = elapsed
    thinking["total_seconds"] = int(thinking.get("total_seconds", 0)) + max(0, elapsed - previous)
    thinking["max_seconds"] = max(int(thinking.get("max_seconds", 0)), elapsed)


def _close_thinking(status: dict[str, Any]) -> None:
    thinking = status.setdefault("thinking", _empty_thinking())
    thinking["current_seconds"] = 0
    thinking["current_chunks"] = 0
    thinking["since_at"] = None


def _apply_event(driver, status: dict[str, Any], event: dict[str, Any], now: float | None = None) -> None:
    current = time.time() if now is None else now
    now_iso = datetime.fromtimestamp(current, timezone.utc).isoformat()
    status["event_count"] += 1
    status["last_event_at"] = now_iso
    status["last_heartbeat_at"] = now_iso
    thinking = status.setdefault("thinking", _empty_thinking())
    _refresh_thinking(status, current)
    if event.get("assistant_turn"):
        status["assistant_turn_count"] = status.get("assistant_turn_count", 0) + 1
    for key in ("session_id", "model"):
        if event.get(key):
            status[key] = event[key]
    if event.get("assistant_text"):
        status["result_preview"] = str(event["assistant_text"])[:500]
    if event.get("has_result"):
        for key in ("is_error", "result_subtype", "duration_ms", "max_turns_reached", "outcome"):
            if key in event:
                status[key] = event[key]
        if event.get("subtype") is not None:
            status["result_subtype"] = event["subtype"]
        status["has_result"] = True
        if event.get("result_text"):
            status["result_preview"] = str(event["result_text"])[:500]
    for key in ("error_text", "permission_error", "blocked_terminated", "max_turns_reached"):
        if event.get(key):
            status["last_error" if key == "error_text" else key] = event[key]
    if event.get("thinking") and not event.get("progress"):
        if not thinking.get("since_at"):
            thinking["since_at"] = now_iso
            thinking["segments"] = int(thinking.get("segments", 0)) + 1
        thinking["current_chunks"] = int(thinking.get("current_chunks", 0)) + 1
        thinking["total_chunks"] = int(thinking.get("total_chunks", 0)) + 1
        thinking["max_chunks"] = max(int(thinking.get("max_chunks", 0)), thinking["current_chunks"])
        _refresh_thinking(status, current)
    elif event.get("progress"):
        status["last_progress_at"] = now_iso
        _close_thinking(status)


def _preflight_error(directory: Path, slug: str, message: str, *, dry_run: bool = False) -> None:
    if not dry_run and directory.parent.is_dir():
        write_status(directory / f"{slug}.jsonl.status.json", {
            "schema_version": 2, "exited": True, "is_error": True,
            "aborted_without_result": True, "derived_state": "ABORTED_NO_RESULT",
            "last_error": message, "exited_at": _now(),
        }, [])


def _preflight(args, directory: Path, message: str) -> None:
    if args.dir:
        _preflight_error(directory, args.slug, message, dry_run=args.dry_run)


def _terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
        else:
            os.killpg(process.pid, 9)
    except (OSError, subprocess.SubprocessError):
        try:
            process.kill()
        except OSError:
            pass
    try:
        process.wait(timeout=5)
    except subprocess.SubprocessError:
        pass


def _is_stale_lock(lock: Path, *, max_age_seconds: float = 30.0) -> bool:
    now = time.time()
    try:
        raw = lock.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    except (OSError, UnicodeError):
        raw = ""
    record: dict[str, Any] | None = None
    if raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                record = parsed
        except ValueError:
            record = None
    if record is not None:
        created_raw = record.get("created_at")
        created_age: float | None = None
        if isinstance(created_raw, str):
            try:
                created_age = now - datetime.fromisoformat(created_raw.replace("Z", "+00:00")).timestamp()
            except ValueError:
                created_age = None
        # 超过时效上限直接回收，避免 Windows PID 复用导致旧锁永久阻塞审计台账。
        if created_age is not None and created_age > max_age_seconds:
            return True
        alive = process_alive(record.get("pid"))
        if alive is False:
            return True
        if alive is True:
            return False
        if created_age is not None:
            return False
    try:
        return now - lock.stat().st_mtime > max_age_seconds
    except OSError:
        return False


def _history(status: dict[str, Any]) -> None:
    state_root = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state")))
    directory = state_root / "agent-plugins" / "subagent-dispatch"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "history.jsonl"
    lock = directory / "history.lock"
    deadline = time.monotonic() + 5
    while True:
        try:
            handle = lock.open("x", encoding="utf-8")
            break
        except FileExistsError:
            if _is_stale_lock(lock):
                try:
                    lock.unlink(missing_ok=True)
                except PermissionError:
                    time.sleep(0.05)
                continue
            if time.monotonic() >= deadline:
                warning = f"[subagent-dispatch] history lock timeout after 5s: {lock}; skipped history entry"
                print(redact_text(warning), file=sys.stderr, flush=True)
                return
            time.sleep(0.05)
    try:
        with handle:
            handle.write(json.dumps({"pid": os.getpid(), "created_at": _now()}) + "\n")
            handle.flush()
            with target.open("a", encoding="utf-8", newline="\n") as history:
                history.write(json.dumps(status, ensure_ascii=False, sort_keys=True) + "\n")
    finally:
        try:
            lock.unlink(missing_ok=True)
        except OSError:
            pass


def _dirty(cwd: Path) -> bool:
    try:
        result = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def run(args) -> tuple[dict[str, Any], int]:
    try:
        soft_timeout_ratio = float(getattr(args, "soft_timeout_ratio", 0.8))
    except (TypeError, ValueError) as exc:
        raise RunnerError("--soft-timeout-ratio 必须是数值") from exc
    if not (0 <= soft_timeout_ratio < 1):
        raise RunnerError("--soft-timeout-ratio 必须满足 0 <= x < 1（0 表示禁用软阈值）")
    if bool(args.skill) == bool(args.no_skill):
        message = "--skill 与 --no-skill 必须且只能传一个"
        _preflight(args, Path(args.dir or "."), message)
        raise RunnerError(message)
    cfg = load_config()
    model_id = args.model
    if model_id not in cfg.models:
        message = f"模型未在本地配置中绑定: {model_id}"
        _preflight(args, Path(args.dir or "."), message)
        raise RunnerError(message)
    model_cfg = cfg.models[model_id]
    try:
        effective_harness, effective_carrier_model = resolve_model_harness(
            model_id, model_cfg, getattr(args, "harness", "")
        )
    except ConfigError as exc:
        message = str(exc)
        _preflight(args, Path(args.dir or "."), message)
        raise RunnerError(message, 2) from exc
    cwd = Path(args.cwd or os.getcwd()).resolve()
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    directory = Path(args.dir).expanduser() if args.dir else cwd / "skills-output" / "subagent-dispatch" / "subagent-dispatch" / timestamp
    if args.slug in {".", ".."} or "/" in args.slug or "\\" in args.slug:
        raise RunnerError("非法 slug")
    if args.mode == "B1" and not args.allow_dirty and _dirty(cwd):
        message = "B1 要求目标 Git 工作区干净；请先提交/暂存改动或显式 --allow-dirty"
        _preflight(args, directory, message)
        raise RunnerError(message)
    if not args.dry_run and directory.exists() and not directory.is_dir():
        raise RunnerError(f"输出路径不是目录: {directory}")
    try:
        skills = resolve_skills(args.skill, cwd) if args.skill else []
        if args.prompt_file:
            prompt_path = Path(args.prompt_file).expanduser()
            prompt_text = prompt_path.read_text(encoding="utf-8")
        else:
            prompt_text = args.prompt_text
        if not prompt_text.strip():
            raise RunnerError("prompt 不得为空")
    except (OSError, UnicodeError, ValueError) as exc:
        message = str(exc)
        _preflight(args, directory, message)
        raise RunnerError(message) from exc
    timeout = args.timeout_seconds if args.timeout_seconds is not None else model_cfg.get("timeout_sec") or 1800
    harness_env = cfg.harnesses.get(effective_harness, {}).get("env", {})
    merged_env = {**harness_env, **_env(args.env)}
    plan = ExecutionPlan(
        carrier=effective_harness, mode=args.mode, slug=args.slug, out_dir=str(directory),
        model=effective_carrier_model, prompt_file=args.prompt_file or "", prompt_text=args.prompt_text,
        cwd=str(cwd), reasoning_effort=args.reasoning_effort or model_cfg.get("default_effort", ""),
        max_turns=args.max_turns, resume_session_id=args.resume, json_schema=args.json_schema,
        timeout_seconds=timeout, extra_env=merged_env,
    )
    driver = get_driver(plan.carrier)
    try:
        spec = driver.build_spec(plan)
    except DriverError as exc:
        raise RunnerError(str(exc), 5 if isinstance(exc, DependencyError) else 2) from exc
    merged_path = directory / ".work" / f"{args.slug}.merged.prompt.md"
    if args.dry_run:
        dry_payload: dict[str, Any] = {
            "dry_run": True,
            "model_id": model_id,
            "model": effective_carrier_model,
            "carrier": plan.carrier,
            "skills": [{"name": item.name, "path": str(item.path)} for item in skills],
            "dir": str(directory),
            "spec": spec,
        }
        if _needs_tianshu_prompt_file(plan, skills):
            preview_plan = ExecutionPlan(
                carrier=plan.carrier, mode=plan.mode, slug=plan.slug, out_dir=plan.out_dir,
                model=plan.model, prompt_file=str(merged_path), prompt_text="",
                cwd=plan.cwd, reasoning_effort=plan.reasoning_effort, max_turns=plan.max_turns,
                resume_session_id=plan.resume_session_id, json_schema=plan.json_schema,
                timeout_seconds=plan.timeout_seconds, extra_env=dict(plan.extra_env),
            )
            dry_payload["spec"] = driver.build_spec(preview_plan)
            dry_payload["planned_prompt_file"] = str(merged_path)
        return dry_payload, 0
    directory.mkdir(parents=True, exist_ok=True)
    status_path = directory / f"{args.slug}.jsonl.status.json"
    jsonl_path = directory / f"{args.slug}.jsonl"
    stderr_path = directory / f"{args.slug}.jsonl.stderr.log"
    for old_log in (jsonl_path, stderr_path, directory / f"{args.slug}.debug.log"):
        old_log.unlink(missing_ok=True)
    if skills:
        merged_path = merge_skills_into_prompt(prompt_text, skills, merged_path)
        plan.prompt_file, plan.prompt_text = str(merged_path), ""
        spec = driver.build_spec(plan)
    elif _needs_tianshu_prompt_file(plan, skills):
        atomic_write_text(merged_path, plan.prompt_text)
        plan.prompt_file, plan.prompt_text = str(merged_path), ""
        spec = driver.build_spec(plan)
    status_path.unlink(missing_ok=True)
    quiet = bool(getattr(args, "quiet", False))
    thinking_stall_seconds = float(getattr(args, "thinking_stall_seconds", 600.0))
    thinking_stall_chunks = int(getattr(args, "thinking_stall_chunks", 100000))
    log_bytes_limit = int(getattr(args, "log_bytes_limit", 268435456))
    started = time.monotonic()
    started_at = _now()
    status = {
        "schema_version": 2, "run_id": args.slug, "carrier": plan.carrier, "model_id": model_id,
        "model": plan.model, "mode": plan.mode, "wrapper_pid": os.getpid(), "pid": None,
        "exited": False, "started_at": started_at, "last_event_at": started_at,
        "last_heartbeat_at": started_at, "last_progress_at": started_at, "event_count": 0,
        "assistant_turn_count": 0, "has_result": False, "is_error": False, "result_subtype": None,
        "num_turns": None, "max_turns_reached": False, "prompt_ack_timeout": False,
        "permission_error": False, "blocked_terminated": False, "aborted_without_result": False, "derived_state": "STARTING",
        "jsonl_path": str(jsonl_path), "status_path": str(status_path), "stderr_path": str(stderr_path),
        "worktree_path": None, "thinking": _empty_thinking(),
        "log_bytes": {"jsonl": 0, "stderr": 0},
        "timeout_seconds": timeout, "soft_timeout_ratio": soft_timeout_ratio,
        "soft_timeout_warned": False, "soft_timeout_at": None,
        "soft_timeout_delivery": "sidecar+stderr+wait-alert" if soft_timeout_ratio > 0 else "disabled",
    }
    write_status(status_path, status, cfg.secrets)
    if not quiet:
        _emit_progress(args.slug, status, started, cfg.secrets, state="STARTING")
    worktree_path: Path | None = None
    initial_worktree_head: str | None = None
    process: subprocess.Popen | None = None
    lines: list[str] = []
    timed_out = False
    execution_failed = False
    try:
        if spec.get("worktree_slug") and not driver.supports_native_worktree:
            worktree_path = Path(spec["cwd"])
            status["worktree_path"] = str(worktree_path)
        repository_root = Path(plan.cwd or ".").resolve()
        if worktree_path is not None:
            worktree_path.parent.mkdir(parents=True, exist_ok=True)
        for command in spec.get("pre_commands", []):
            subprocess.run(command_line(resolve_executable(command[0], *command[1:])),
                           cwd=repository_root, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, encoding="utf-8", timeout=60, check=True)
        if worktree_path is not None and worktree_path.exists():
            initial_worktree_head = _worktree_head(worktree_path)
        argv = resolve_executable(spec["argv"][0], *spec["argv"][1:])
        stdin_data = None
        if spec.get("stdin_mode") in {"prompt", "prompt_file"}:
            stdin_data = prompt_text if not skills else merged_path.read_text(encoding="utf-8")
        kwargs: dict[str, Any] = {"cwd": spec.get("cwd") or None, "env": {**os.environ, **spec.get("env", {})},
                                  "stdin": subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                                  "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        process = subprocess.Popen(command_line(argv), **kwargs)
        status["pid"] = process.pid
        write_status(status_path, status, cfg.secrets)
        lock = threading.Lock()
        last_write = [0.0]
        thinking_limit_written = [False]
        stderr_limit_written = [False]

        def consume_stdout() -> None:
            assert process is not None and process.stdout is not None
            with jsonl_path.open("a", encoding="utf-8", newline="\n") as output:
                for raw in process.stdout:
                    text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    masked = redact_text(text, cfg.secrets)
                    encoded = (masked + "\n").encode("utf-8")
                    output.write(masked + "\n")
                    output.flush()
                    with lock:
                        lines.append(masked)
                        try:
                            payload = json.loads(masked) if masked.strip().startswith("{") else None
                            event = driver.normalize_event(payload) if isinstance(payload, dict) else {}
                        except ValueError:
                            event = {}
                        previous_thinking = status["thinking"]
                        previous_seconds = int(previous_thinking.get("current_seconds", 0))
                        previous_chunks = int(previous_thinking.get("current_chunks", 0))
                        _apply_event(driver, status, event)
                        status["log_bytes"]["jsonl"] = int(status["log_bytes"].get("jsonl", 0)) + len(encoded)
                        thinking = status["thinking"]
                        if not thinking.get("since_at"):
                            thinking_limit_written[0] = False
                        thinking_limit = (
                            thinking.get("since_at") is not None
                            and (
                                (
                                    int(thinking.get("current_seconds", 0)) >= thinking_stall_seconds
                                    and previous_seconds < thinking_stall_seconds
                                )
                                or (
                                    int(thinking.get("current_chunks", 0)) >= thinking_stall_chunks
                                    and previous_chunks < thinking_stall_chunks
                                )
                            )
                        )
                        if thinking_limit:
                            thinking_limit_written[0] = True
                        if time.monotonic() - last_write[0] >= 15 or event.get("has_result") or event.get("error_text") or status["event_count"] == 1 or thinking_limit:
                            last_write[0] = time.monotonic()
                            write_status(status_path, status, cfg.secrets)
                            if not quiet:
                                _emit_progress(args.slug, status, started, cfg.secrets, state="RUNNING")

        def consume_stderr() -> None:
            assert process is not None and process.stderr is not None
            with stderr_path.open("a", encoding="utf-8", newline="\n") as output:
                for raw in process.stderr:
                    masked = redact_text(raw.decode("utf-8", errors="replace"), cfg.secrets)
                    output.write(masked)
                    output.flush()
                    with lock:
                        status["log_bytes"]["stderr"] = int(status["log_bytes"].get("stderr", 0)) + len(masked.encode("utf-8"))
                        stderr_limit = (
                            status["log_bytes"]["stderr"] >= log_bytes_limit
                            and not stderr_limit_written[0]
                        )
                        if stderr_limit:
                            stderr_limit_written[0] = True
                        if time.monotonic() - last_write[0] >= 15 or stderr_limit:
                            last_write[0] = time.monotonic()
                            write_status(status_path, status, cfg.secrets)

        def write_stdin() -> None:
            assert process is not None and process.stdin is not None
            try:
                process.stdin.write(stdin_data.encode("utf-8"))
            except (BrokenPipeError, OSError):
                # A fast carrier may finish before consuming stdin; its result is authoritative.
                pass
            finally:
                try:
                    process.stdin.close()
                except (BrokenPipeError, OSError):
                    pass

        stdin_thread: threading.Thread | None = None
        if stdin_data is not None:
            stdin_thread = threading.Thread(target=write_stdin, daemon=True)
        stdout_thread = threading.Thread(target=consume_stdout, daemon=True)
        stderr_thread = threading.Thread(target=consume_stderr, daemon=True)
        stdout_thread.start()
        stderr_thread.start()
        if stdin_thread is not None:
            stdin_thread.start()
        timed_out = False
        while process.poll() is None:
            if time.monotonic() - started >= timeout:
                timed_out = True
                _terminate(process)
                break
            with lock:
                soft_threshold_seconds = timeout * soft_timeout_ratio
                if (
                    soft_timeout_ratio > 0
                    and not status.get("soft_timeout_warned")
                    and not status.get("has_result")
                    and process.poll() is None
                    and time.monotonic() - started >= soft_threshold_seconds
                ):
                    status["soft_timeout_warned"] = True
                    status["soft_timeout_at"] = _now()
                    live_result: bool | None = None
                    if getattr(driver, "supports_live_request", False):
                        try:
                            live_result = bool(driver.request_wrap_up(plan, status))
                        except Exception:
                            # 扩展点故障视为未送达，继续监控子进程直至硬上限。
                            live_result = False
                    last_write[0] = time.monotonic()
                    write_status(status_path, status, cfg.secrets)
                    if not quiet:
                        _emit_soft_timeout(args.slug, status, started, cfg.secrets,
                                           timeout=timeout, threshold=soft_threshold_seconds,
                                           live_result=live_result)
                thinking = status["thinking"]
                if not thinking.get("since_at"):
                    thinking_limit_written[0] = False
                elif not thinking_limit_written[0]:
                    _refresh_thinking(status)
                    if (
                        int(thinking.get("current_seconds", 0)) >= thinking_stall_seconds
                        or int(thinking.get("current_chunks", 0)) >= thinking_stall_chunks
                    ):
                        thinking_limit_written[0] = True
                        last_write[0] = time.monotonic()
                        write_status(status_path, status, cfg.secrets)
                        if not quiet:
                            _emit_progress(args.slug, status, started, cfg.secrets, state="RUNNING")
            time.sleep(0.05)
        process.wait(timeout=10)
        if stdin_thread is not None:
            stdin_thread.join(timeout=5)
        stdout_thread.join(timeout=10)
        stderr_thread.join(timeout=10)
        _refresh_thinking(status)
        status["exit_code"] = process.returncode
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
        execution_failed = True
        if process is not None:
            _terminate(process)
        status["last_error"] = redact_text(str(exc), cfg.secrets)
        status["derived_state"] = "ABORTED_NO_RESULT"
        status["aborted_without_result"] = True
        status["exit_code"] = 5
        code = 5
    finally:
        if (
            worktree_path is not None
            and worktree_path.exists()
            and execution_failed
            and process is None
            and _worktree_is_clean(worktree_path)
        ):
            removed = subprocess.run(
                ["git", "worktree", "remove", "--force", str(worktree_path)],
                cwd=repository_root,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            if removed.returncode == 0 and not worktree_path.exists():
                status["worktree_path"] = None
                status["worktree_cleanup_reason"] = "startup_failed_clean"
    duration_ms = int((time.monotonic() - started) * 1000)
    final = driver.derive_status(plan, lines, exit_code=status.get("exit_code"))
    final.update({
        key: value
        for key, value in status.items()
        if key not in {"has_result", "is_error", "derived_state", "num_turns", "result_subtype", "max_turns_reached", "outcome", "permission_error", "blocked_terminated", "last_error"}
    })
    if status.get("permission_error"):
        final["permission_error"] = True
    if status.get("blocked_terminated"):
        final["blocked_terminated"] = True
    if not final.get("last_error") and status.get("last_error"):
        final["last_error"] = status["last_error"]
    if worktree_path is not None and not worktree_path.exists():
        final["worktree_path"] = None
    elif process is not None and worktree_path is not None and worktree_path.exists():
        current_worktree_head = _worktree_head(worktree_path)
        worktree_head_changed = bool(
            initial_worktree_head
            and current_worktree_head
            and current_worktree_head != initial_worktree_head
        )
        final["worktree_head_changed"] = worktree_head_changed
        final["worktree_rivet_dirty"] = (worktree_path / ".rivet").exists()
        if worktree_head_changed:
            warnings_list = list(final.get("warnings") or [])
            warnings_list.append(
                f"worktree HEAD 在子进程执行期间由 {initial_worktree_head[:12]} 变更为 {current_worktree_head[:12]}，"
                "可能存在越权 git commit，请在合并前核查提交历史"
            )
            final["warnings"] = warnings_list
    final_max_turns = bool(final.get("max_turns_reached") or status.get("max_turns_reached"))
    final_state = (
        status["derived_state"]
        if execution_failed
        else ("MAX_TURNS_REACHED" if final_max_turns else final["derived_state"])
    )
    final.update({"has_result": status["has_result"], "is_error": status["is_error"], "result_subtype": status["result_subtype"],
                  "num_turns": final["num_turns"], "max_turns_reached": final_max_turns,
                  "exited": True, "exited_at": _now(), "duration_ms": duration_ms, "wall_duration_ms": duration_ms,
                  "timed_out": timed_out, "derived_state": final_state})
    if not timed_out and not execution_failed and not final.get("has_result"):
        try:
            has_stderr = stderr_path.is_file() and stderr_path.stat().st_size > 0
        except OSError:
            has_stderr = False
        if has_stderr:
            stderr_max_turns, stderr_error = parse_stderr_terminal(stderr_path, cfg.secrets)
            if stderr_max_turns:
                final["max_turns_reached"] = True
                final["derived_state"] = "MAX_TURNS_REACHED"
                final["aborted_without_result"] = False
                if not final.get("last_error"):
                    final["last_error"] = stderr_error or "Error: max turns reached"
            elif stderr_error and not final.get("last_error"):
                final["last_error"] = stderr_error
    if timed_out:
        final.update({"derived_state": "ABORTED_NO_RESULT", "timed_out": True, "aborted_without_result": True, "last_error": f"timeout after {timeout}s", "exit_code": 4})
        code = 4
    elif execution_failed or status.get("exit_code") == 5:
        code = 5
    elif final["derived_state"] == "DONE_OK":
        code = 0
    else:
        code = 3
    final["exit_code"] = code
    result_path: str | None = None
    result_extract_error: str | None = None
    if final["derived_state"] == "DONE_OK" and final.get("has_result"):
        destination = directory / f"{args.slug}.result.md"
        try:
            extracted = extract(jsonl_path=jsonl_path, out=destination)
            result_path = str(extracted["result_path"])
        except Exception as exc:
            # 提取或落盘失败时如实降级，不谎报结果已写入磁盘。
            result_path = None
            result_extract_error = redact_text(str(exc), cfg.secrets)
    final["result_path"] = result_path
    if result_extract_error is not None:
        final["result_extract_error"] = result_extract_error
    write_status(status_path, final, cfg.secrets)
    if not quiet:
        _emit_progress(args.slug, final, started, cfg.secrets, state=final["derived_state"])
    summary = {key: final.get(key) for key in ("run_id", "carrier", "model_id", "model", "state", "exit_code", "duration_ms", "session_id", "has_result", "is_error", "result_path", "status_path", "jsonl_path", "worktree_path")}
    summary["state"] = final["derived_state"]
    summary["result_path"] = result_path
    if final.get("outcome") is not None:
        summary["outcome"] = final["outcome"]
    if result_extract_error is not None:
        summary["result_extract_error"] = result_extract_error
    _history(_safe(final, cfg.secrets))
    return {"run": summary, "status": final}, code


def _needs_tianshu_prompt_file(plan: ExecutionPlan, skills: list[Any]) -> bool:
    return (
        plan.carrier == "tianshu"
        and not skills
        and bool(plan.prompt_text)
        and (len(plan.prompt_text) > 1024 or "\n" in plan.prompt_text or "\r" in plan.prompt_text)
    )


def _worktree_head(path: Path) -> str | None:
    try:
        probe = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if probe.returncode != 0:
        return None
    head = (probe.stdout or "").strip()
    return head or None


def _worktree_is_clean(path: Path) -> bool:
    try:
        probe = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and (probe.stdout or "").strip() == ""


def _emit_soft_timeout(
    slug: str,
    status: dict[str, Any],
    started: float,
    secrets: tuple[str, ...],
    *,
    timeout: float,
    threshold: float,
    live_result: bool | None,
) -> None:
    elapsed = max(0, int(time.monotonic() - started))
    if live_result is None:
        delivery = "live_request=unsupported note=当前载体不支持运行中实时注入，未向子代理注入任何指令，进程继续运行"
    elif live_result:
        delivery = "live_request=sent note=已请求子代理收尾，进程继续运行"
    else:
        delivery = "live_request=rejected note=实时收尾请求未送达，未向子代理注入任何指令，进程继续运行"
    line = (
        f"[subagent-dispatch] {slug} SOFT_TIMEOUT elapsed={elapsed}s "
        f"threshold={threshold:g}s timeout={timeout:g}s at={status.get('soft_timeout_at')} "
        f"{delivery}"
    )
    print(redact_text(line, secrets), file=sys.stderr, flush=True)


def _emit_progress(slug: str, status: dict[str, Any], started: float, secrets: tuple[str, ...], *, state: str | None = None) -> None:
    current = state or str(status.get("derived_state") or "RUNNING")
    elapsed = max(0, int(time.monotonic() - started))
    turns = status.get("num_turns")
    if turns is None:
        turns = status.get("assistant_turn_count", 0)
    events = int(status.get("event_count", 0))
    thinking = status.get("thinking") if isinstance(status.get("thinking"), dict) else {}
    think_seconds = int(thinking.get("current_seconds", 0))
    think_chunks = int(thinking.get("current_chunks", 0))
    line = (
        f"[subagent-dispatch] {slug} {current} events={events} turns={turns} elapsed={elapsed}s "
        f"think={think_seconds}s/{think_chunks}c"
    )
    print(redact_text(line, secrets), file=sys.stderr, flush=True)


def _env(items: list[str]) -> dict[str, str]:
    result = {}
    for item in items:
        if "=" not in item:
            raise RunnerError("--env 必须为 KEY=VALUE")
        key, value = item.split("=", 1)
        result[key.strip()] = value
    return result
