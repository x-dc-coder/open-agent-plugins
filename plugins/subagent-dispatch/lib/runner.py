"""Cross-carrier execution with incremental streams, sidecars, and audit history."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib.baselines import baseline_for, load_baselines
from lib.config import Config, ConfigError, load_config, resolve_model_harness
from lib.drivers import CarrierDriver, DependencyError, DriverError, ExecutionPlan, command_line, get_driver, resolve_executable
from lib.doctor import probe_carrier_help_flags, probe_carrier_version
from lib.extract import extract, extract_normalized
from lib.fs import atomic_write_text
from lib.monitor import parse_stderr_terminal, process_alive
from lib.redact import redact_jsonl_line, redact_text, redact_value
from lib.skills import merge_skills_into_prompt, resolve_skills
from lib.state import StreamAccumulator, derive_terminal_state, initial_sidecar
from lib.versions import classify_drift, snapshot_path, state_directory


class RunnerError(RuntimeError):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe(value: Any, secrets: list[str]) -> Any:
    return redact_value(value, secrets)


def write_status(path: Path, status: dict[str, Any], secrets: list[str]) -> None:
    atomic_write_text(path, json.dumps(_safe(status, secrets), ensure_ascii=False, sort_keys=True, indent=2) + "\n")


def _empty_thinking() -> dict[str, Any]:
    return {"current_seconds": 0, "current_chunks": 0, "max_seconds": 0, "max_chunks": 0,
            "total_seconds": 0, "total_chunks": 0, "segments": 0, "since_at": None}


def _refresh_thinking(status: dict[str, Any], now: float | None = None) -> None:
    thinking = status.setdefault("thinking", _empty_thinking())
    if not thinking.get("since_at"):
        return
    try:
        started = datetime.fromisoformat(str(thinking["since_at"]).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return
    elapsed = max(0, int((time.time() if now is None else now) - started))
    previous = int(thinking.get("current_seconds", 0))
    thinking["current_seconds"] = elapsed
    thinking["total_seconds"] = int(thinking.get("total_seconds", 0)) + max(0, elapsed - previous)
    thinking["max_seconds"] = max(int(thinking.get("max_seconds", 0)), elapsed)


def _close_thinking(status: dict[str, Any]) -> None:
    thinking = status.setdefault("thinking", _empty_thinking())
    thinking.update({"current_seconds": 0, "current_chunks": 0, "since_at": None})


def _apply_event(status: dict[str, Any], event: dict[str, Any], now: float | None = None) -> None:
    """Update liveness/thinking metadata; structured fields belong to StreamAccumulator."""
    current = time.time() if now is None else now
    now_iso = datetime.fromtimestamp(current, timezone.utc).isoformat()
    status["last_event_at"] = now_iso
    status["last_heartbeat_at"] = now_iso
    thinking = status.setdefault("thinking", _empty_thinking())
    _refresh_thinking(status, current)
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
        write_status(directory / f"{slug}.jsonl.status.json", initial_sidecar(
            ExecutionPlan(carrier="grok", mode="A1", slug=slug, out_dir=str(directory), model="unknown", prompt_text="(error)"),
            exited=True, is_error=True, aborted_without_result=True, derived_state="ABORTED_NO_RESULT",
            last_error=message, exited_at=_now()), [])


def _preflight(args: Any, directory: Path, message: str) -> None:
    if args.dir:
        _preflight_error(directory, args.slug, message, dry_run=args.dry_run)


def _terminate(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
        else:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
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
            record = parsed if isinstance(parsed, dict) else None
        except ValueError:
            pass
    if record is not None:
        created_age: float | None = None
        if isinstance(record.get("created_at"), str):
            try:
                created_age = now - datetime.fromisoformat(record["created_at"].replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
        if created_age is not None and created_age > max_age_seconds:
            return True
        alive = process_alive(record.get("pid"))
        if alive is False:
            return True
        if alive is True or created_age is not None:
            return False
    try:
        return now - lock.stat().st_mtime > max_age_seconds
    except OSError:
        return False


def _history(status: dict[str, Any]) -> None:
    directory = state_directory()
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
                print(redact_text(f"[subagent-dispatch] history lock timeout after 5s: {lock}; skipped history entry"), file=sys.stderr, flush=True)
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
        result = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, encoding="utf-8", timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and bool(result.stdout.strip())


def _validate_args(args: Any) -> float:
    try:
        ratio = float(getattr(args, "soft_timeout_ratio", 0.8))
    except (TypeError, ValueError) as exc:
        raise RunnerError("--soft-timeout-ratio 必须是数值") from exc
    if not (0 <= ratio < 1):
        raise RunnerError("--soft-timeout-ratio 必须满足 0 <= x < 1（0 表示禁用软阈值）")
    if bool(args.skill) == bool(args.no_skill):
        message = "--skill 与 --no-skill 必须且只能传一个"
        _preflight(args, Path(args.dir or "."), message)
        raise RunnerError(message)
    return ratio


def _prepare_run(args: Any, ratio: float) -> dict[str, Any]:
    cfg = load_config()
    model_id = args.model
    if model_id not in cfg.models:
        message = f"模型未在本地配置中绑定: {model_id}"
        _preflight(args, Path(args.dir or "."), message)
        raise RunnerError(message)
    model_cfg = cfg.models[model_id]
    try:
        harness, carrier_model = resolve_model_harness(model_id, model_cfg, getattr(args, "harness", ""))
    except ConfigError as exc:
        _preflight(args, Path(args.dir or "."), str(exc))
        raise RunnerError(str(exc), 2) from exc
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
        prompt_text = Path(args.prompt_file).expanduser().read_text(encoding="utf-8") if args.prompt_file else args.prompt_text
        if not prompt_text.strip():
            raise RunnerError("prompt 不得为空")
    except (OSError, UnicodeError, ValueError) as exc:
        _preflight(args, directory, str(exc))
        raise RunnerError(str(exc)) from exc
    timeout = args.timeout_seconds if args.timeout_seconds is not None else model_cfg.get("timeout_sec") or 1800
    merged_env = {**cfg.harnesses.get(harness, {}).get("env", {}), **_env(args.env)}
    plan = ExecutionPlan(carrier=harness, mode=args.mode, slug=args.slug, out_dir=str(directory), model=carrier_model,
                         prompt_file=args.prompt_file or "", prompt_text=args.prompt_text, cwd=str(cwd),
                         reasoning_effort=args.reasoning_effort or model_cfg.get("default_effort", ""),
                         max_turns=args.max_turns, resume_session_id=args.resume, json_schema=args.json_schema,
                         timeout_seconds=timeout, extra_env=merged_env)
    driver = get_driver(plan.carrier)
    try:
        spec = driver.build_spec(plan)
    except DriverError as exc:
        raise RunnerError(str(exc), 5 if isinstance(exc, DependencyError) else 2) from exc
    return {"cfg": cfg, "model_id": model_id, "model_cfg": model_cfg, "plan": plan, "driver": driver,
            "spec": spec, "skills": skills, "prompt_text": prompt_text, "directory": directory,
            "merged_path": directory / ".work" / f"{args.slug}.merged.prompt.md", "ratio": ratio}


def _needs_inline_prompt_file(plan: ExecutionPlan, skills: list[Any], driver: CarrierDriver | None = None) -> bool:
    driver = driver or get_driver(plan.carrier)
    limit = driver.max_inline_prompt_bytes
    return bool(not skills and plan.prompt_text and limit is not None and
                (len(plan.prompt_text.encode("utf-8")) > limit or "\n" in plan.prompt_text or "\r" in plan.prompt_text))


def _worktree_head(path: Path) -> str | None:
    try:
        probe = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, encoding="utf-8", timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return (probe.stdout or "").strip() if probe.returncode == 0 else None


def _worktree_is_clean(path: Path) -> bool:
    try:
        probe = subprocess.run(["git", "status", "--porcelain"], cwd=path, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, encoding="utf-8", timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and not (probe.stdout or "").strip()


def _prepare_worktree(ctx: dict[str, Any], status: dict[str, Any]) -> tuple[subprocess.Popen | None, Path | None, str | None]:
    plan, spec, driver = ctx["plan"], ctx["spec"], ctx["driver"]
    process = None
    worktree_path = Path(spec["cwd"]) if spec.get("worktree_slug") and not driver.supports_native_worktree else None
    initial_head = None
    ctx["worktree_path"] = worktree_path
    if worktree_path is not None:
        status["worktree_path"] = str(worktree_path)
        worktree_path.parent.mkdir(parents=True, exist_ok=True)
    for command in spec.get("pre_commands", []):
        subprocess.run(command_line(resolve_executable(command[0], *command[1:])), cwd=Path(plan.cwd or ".").resolve(),
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", timeout=60, check=True)
    if worktree_path is not None and worktree_path.exists():
        initial_head = _worktree_head(worktree_path)
        ctx["had_rivet_before"] = (worktree_path / ".rivet").exists()
    else:
        ctx["had_rivet_before"] = False
    _drift_response(ctx, ctx["args"])
    stage_info = spec.get("stage_prompt_file")
    if isinstance(stage_info, dict) and stage_info.get("src") and stage_info.get("dst"):
        staged_dst = Path(stage_info["dst"])
        atomic_write_text(staged_dst, Path(stage_info["src"]).read_text(encoding="utf-8"))
        ctx["staged_prompt_path"] = staged_dst
    argv = resolve_executable(spec["argv"][0], *spec["argv"][1:])
    stdin_data = ctx["prompt_text"] if spec.get("stdin_mode") in {"prompt", "prompt_file"} else None
    if spec.get("stdin_mode") in {"prompt", "prompt_file"} and ctx["skills"]:
        stdin_data = ctx["merged_path"].read_text(encoding="utf-8")
    kwargs: dict[str, Any] = {"cwd": spec.get("cwd") or None, "env": {**os.environ, **spec.get("env", {})},
                              "stdin": subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
                              "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen(command_line(argv), **kwargs)
    status["pid"] = process.pid
    return process, worktree_path, initial_head


class _StreamPump:
    def __init__(self, process: subprocess.Popen, ctx: dict[str, Any], status: dict[str, Any], status_path: Path,
                 started: float, jsonl_path: Path, stderr_path: Path):
        self.process, self.ctx, self.status, self.status_path = process, ctx, status, status_path
        self.started, self.jsonl_path, self.stderr_path = started, jsonl_path, stderr_path
        self.lock = threading.Lock()
        self.last_write = 0.0
        self.thinking_limit_written = False
        self.stderr_limit_written = False
        self.accumulator = StreamAccumulator(ctx["driver"])
        self.stdin_data = ctx["prompt_text"] if ctx["spec"].get("stdin_mode") in {"prompt", "prompt_file"} else None
        if self.stdin_data is not None and ctx["skills"]:
            self.stdin_data = ctx["merged_path"].read_text(encoding="utf-8")
        args = ctx["args"]
        self.quiet = bool(getattr(args, "quiet", False))
        self.thinking_seconds = float(getattr(args, "thinking_stall_seconds", 600))
        self.thinking_chunks = int(getattr(args, "thinking_stall_chunks", 100000))
        self.log_limit = int(getattr(args, "log_bytes_limit", 268435456))
        self.stdout_thread = threading.Thread(target=self.consume_stdout, daemon=True)
        self.stderr_thread = threading.Thread(target=self.consume_stderr, daemon=True)
        self.stdin_thread = threading.Thread(target=self.write_stdin, daemon=True) if self.stdin_data is not None else None

    def start(self) -> None:
        self.stdout_thread.start()
        self.stderr_thread.start()
        if self.stdin_thread:
            self.stdin_thread.start()

    def join(self) -> None:
        if self.stdin_thread:
            self.stdin_thread.join(timeout=5)
        self.stdout_thread.join(timeout=10)
        self.stderr_thread.join(timeout=10)

    def _thinking_limit(self) -> bool:
        thinking = self.status["thinking"]
        if not thinking.get("since_at"):
            self.thinking_limit_written = False
            return False
        _refresh_thinking(self.status)
        return (int(thinking.get("current_seconds", 0)) >= self.thinking_seconds or
                int(thinking.get("current_chunks", 0)) >= self.thinking_chunks)

    def consume_stdout(self) -> None:
        assert self.process.stdout is not None
        with self.jsonl_path.open("a", encoding="utf-8", newline="\n") as output:
            for raw in self.process.stdout:
                raw_line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                masked, payload, malformed = redact_jsonl_line(raw_line, self.ctx["cfg"].secrets)
                output.write(masked + "\n")
                output.flush()
                line_bytes = len((masked + "\n").encode("utf-8"))
                if malformed:
                    with self.lock:
                        self.accumulator.record_malformed(self.status)
                        self.status["log_bytes"]["jsonl"] += line_bytes
                        if time.monotonic() - self.last_write >= 15:
                            self.flush()
                    continue
                if payload is None:
                    with self.lock:
                        self.status["log_bytes"]["jsonl"] += line_bytes
                    continue
                event = self.accumulator.consume_payload(payload)
                with self.lock:
                    _apply_event(self.status, event)
                    self.accumulator.apply(self.status, event)
                    self.status["log_bytes"]["jsonl"] += line_bytes
                    thinking_limit = self._thinking_limit()
                    self.thinking_limit_written = self.thinking_limit_written or thinking_limit
                    if time.monotonic() - self.last_write >= 15 or event.get("has_result") or event.get("error_text") or self.status["event_count"] == 1 or thinking_limit:
                        self.flush()

    def consume_stderr(self) -> None:
        assert self.process.stderr is not None
        with self.stderr_path.open("a", encoding="utf-8", newline="\n") as output:
            for raw in self.process.stderr:
                masked = redact_text(raw.decode("utf-8", errors="replace"), self.ctx["cfg"].secrets)
                output.write(masked)
                output.flush()
                with self.lock:
                    self.status["log_bytes"]["stderr"] += len(masked.encode("utf-8"))
                    limit = self.status["log_bytes"]["stderr"] >= self.log_limit and not self.stderr_limit_written
                    self.stderr_limit_written = self.stderr_limit_written or limit
                    if time.monotonic() - self.last_write >= 15 or limit:
                        self.flush()

    def write_stdin(self) -> None:
        assert self.process.stdin is not None and self.stdin_data is not None
        try:
            self.process.stdin.write(self.stdin_data.encode("utf-8"))
        except (BrokenPipeError, OSError):
            pass
        finally:
            try:
                self.process.stdin.close()
            except (BrokenPipeError, OSError):
                pass

    def flush(self, state: str = "RUNNING") -> None:
        self.last_write = time.monotonic()
        write_status(self.status_path, self.status, self.ctx["cfg"].secrets)
        if not self.quiet:
            _emit_progress(self.ctx["args"].slug, self.status, self.started, self.ctx["cfg"].secrets, state=state)


def _supervise_process(process: subprocess.Popen, pump: _StreamPump, timeout: int, driver: CarrierDriver) -> bool:
    ctx, status = pump.ctx, pump.status
    while process.poll() is None:
        if time.monotonic() - pump.started >= timeout:
            _terminate(process)
            return True
        with pump.lock:
            threshold = timeout * ctx["ratio"]
            if (ctx["ratio"] > 0 and not status.get("soft_timeout_warned") and not status.get("has_result")
                    and process.poll() is None and time.monotonic() - pump.started >= threshold):
                status["soft_timeout_warned"] = True
                status["soft_timeout_at"] = _now()
                live_result = None
                if driver.supports_live_request:
                    try:
                        live_result = bool(driver.request_wrap_up(ctx["plan"], status))
                    except Exception:
                        live_result = False
                pump.flush()
                if not pump.quiet:
                    _emit_soft_timeout(ctx["args"].slug, status, pump.started, ctx["cfg"].secrets,
                                       timeout=timeout, threshold=threshold, live_result=live_result)
            was_written = pump.thinking_limit_written
            limit = pump._thinking_limit()
            pump.thinking_limit_written = pump.thinking_limit_written or limit
            if limit and not was_written:
                pump.flush()
        time.sleep(0.05)
    process.wait(timeout=10)
    pump.join()
    return False


def _rivet_is_untracked(worktree_path: Path) -> bool:
    try:
        probe = subprocess.run(["git", "ls-files", ".rivet"], cwd=worktree_path, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, encoding="utf-8", timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and not (probe.stdout or "").strip()


def _inspect_worktree_post(status: dict[str, Any], process: subprocess.Popen | None,
                           worktree_path: Path | None, initial_head: str | None,
                           *, had_rivet_before: bool = False) -> None:
    if worktree_path is None or not worktree_path.exists() or process is None:
        return
    current = _worktree_head(worktree_path)
    changed = bool(initial_head and current and initial_head != current)
    status["worktree_head_changed"] = changed
    rivet_dir = worktree_path / ".rivet"
    rivet_exists = rivet_dir.exists()
    status["worktree_rivet_dirty"] = rivet_exists
    rivet_cleaned = False
    if rivet_exists and not had_rivet_before and _rivet_is_untracked(worktree_path):
        shutil.rmtree(rivet_dir, ignore_errors=True)
        rivet_cleaned = not rivet_dir.exists()
    status["worktree_rivet_cleaned"] = rivet_cleaned
    if changed:
        warnings = list(status.get("warnings") or [])
        warnings.append(f"worktree HEAD 在子进程执行期间由 {initial_head[:12]} 变更为 {current[:12]}，可能存在越权 git commit，请在合并前核查提交历史")
        status["warnings"] = warnings


def _drift_check(ctx: dict[str, Any]) -> tuple[str | None, str, dict[str, Any] | None]:
    cfg, plan = ctx["cfg"], ctx["plan"]
    mode = cfg.harnesses.get(plan.carrier, {}).get("version_policy", {}).get("mode", "warn")
    if mode == "off":
        return None, "unknown", None
    from lib.registry import resolve_binary
    binary = resolve_binary(plan.carrier, shutil.which)
    baseline = baseline_for(load_baselines(), plan.carrier)
    version = probe_carrier_version(plan.carrier, binary, baseline) if binary else ""
    flags = probe_carrier_help_flags(plan.carrier, binary, baseline) if binary else None
    status, reasons = classify_drift(version, baseline, flags)
    return version, status, {"mode": mode, "missing_flags": [] if flags is None else sorted(set(baseline["required_flags"]) - set(flags)), "reasons": reasons}


def _drift_response(ctx: dict[str, Any], args: Any) -> None:
    version, status, detail = _drift_check(ctx)
    ctx["drift_info"] = {"carrier_version": version, "drift_status": status, "drift_detail": detail}
    active_status = ctx.get("status")
    if active_status is not None:
        active_status.update({"carrier_version": version, "drift_status": status})
        write_status(Path(active_status["status_path"]), active_status, ctx["cfg"].secrets)
    mode = (detail or {}).get("mode", ctx["cfg"].harnesses.get(ctx["plan"].carrier, {}).get("version_policy", {}).get("mode", "warn"))
    if mode == "off":
        return
    if status not in {"incompatible", "unverified", "unknown"} or getattr(args, "allow_drift", False):
        if status != "in_baseline" and getattr(args, "allow_drift", False):
            ctx["drift_overridden"] = True
        return
    if status == "incompatible" or mode == "strict":
        fallback = ctx["model_cfg"].get("fallback_harness")
        hint = f"--harness {fallback}" if fallback else "--allow-drift"
        missing = (detail or {}).get("missing_flags", [])
        suffix = f"；缺失 flags: {', '.join(missing)}" if missing else ""
        raise RunnerError(f"载体 {ctx['plan'].carrier} 版本漂移 ({status}){suffix}；请使用 {hint} 或 --allow-drift", 5)
    if getattr(args, "quiet", False):
        return
    reasons = (detail or {}).get("reasons", [])
    print(f"[subagent-dispatch] 载体 {ctx['plan'].carrier} 版本漂移: {status} ({', '.join(reasons)})", file=sys.stderr, flush=True)


def _finalize_run(ctx: dict[str, Any], status: dict[str, Any], process: subprocess.Popen | None,
                  timed_out: bool, execution_failed: bool, started: float,
                  worktree_path: Path | None, initial_head: str | None, code_hint: int | None = None) -> tuple[dict[str, Any], int]:
    args, plan, driver, directory = ctx["args"], ctx["plan"], ctx["driver"], ctx["directory"]
    stderr_path = Path(status["stderr_path"])
    if not timed_out and not execution_failed and not status.get("has_result") and stderr_path.is_file() and stderr_path.stat().st_size > 0:
        stderr_max, stderr_error = parse_stderr_terminal(stderr_path, ctx["cfg"].secrets, carrier=plan.carrier)
        if stderr_max:
            status["max_turns_reached"] = True
            status["last_error"] = stderr_error or "Error: max turns reached"
        elif stderr_error and not status.get("last_error"):
            status["last_error"] = stderr_error
    if worktree_path is not None and not worktree_path.exists():
        status["worktree_path"] = None
    else:
        _inspect_worktree_post(status, process, worktree_path, initial_head,
                               had_rivet_before=bool(ctx.get("had_rivet_before", False)))
    raw_exit = process.returncode if process is not None else status.get("carrier_exit_code")
    state, updates = derive_terminal_state({
        **status, "timed_out": timed_out, "execution_failed": execution_failed,
        "process_exited": True, "raw_exit_code": raw_exit, "recorded_state": status.get("derived_state"),
    })
    final = status
    final.update(updates)
    final["derived_state"] = state or "ABORTED_NO_RESULT"
    # Keep the legacy extension point without reparsing the stream.
    if type(driver).derive_status is not CarrierDriver.derive_status:
        legacy = driver.derive_status(plan, [], exit_code=raw_exit)
        for key in ("max_turns_reached", "derived_state", "num_turns", "aborted_without_result"):
            if key in legacy:
                final[key] = legacy[key]
        final["derived_state"] = legacy.get("derived_state", final["derived_state"])
    duration = int((time.monotonic() - started) * 1000)
    final.update({"has_result": status.get("has_result", False), "is_error": status.get("is_error", False),
                  "exited": True, "exited_at": _now(), "duration_ms": duration, "wall_duration_ms": duration,
                  "timed_out": timed_out, "carrier_exit_code": raw_exit})
    if timed_out:
        final.update({"derived_state": "ABORTED_NO_RESULT", "timed_out": True, "aborted_without_result": True,
                      "last_error": f"timeout after {plan.timeout_seconds}s", "exit_code": 4})
        code = 4
    elif execution_failed or raw_exit == 5:
        code = 5
    elif final["derived_state"] == "DONE_OK":
        code = 0
    else:
        code = 3
    if code_hint is not None:
        code = code_hint
    malformed_count = int(final.get("malformed_lines") or 0)
    if final["derived_state"] != "DONE_OK" and malformed_count > 0 and not final.get("last_error"):
        final["last_error"] = f"检测到 {malformed_count} 行损坏的 JSONL 事件流"
    final["exit_code"] = code
    result_path = None
    result_error = None
    if final["derived_state"] == "DONE_OK" and final.get("has_result"):
        try:
            result_path = str(extract_normalized(final, directory / f"{args.slug}.result.md", secrets=ctx["cfg"].secrets)["result_path"])
        except Exception as exc:
            result_error = redact_text(str(exc), ctx["cfg"].secrets)
    final["result_path"] = result_path
    if result_error:
        final["result_extract_error"] = result_error
    write_status(Path(status["status_path"]), final, ctx["cfg"].secrets)
    if not ctx["quiet"]:
        _emit_progress(args.slug, final, started, ctx["cfg"].secrets, state=final["derived_state"])
    summary = {key: final.get(key) for key in ("run_id", "carrier", "model_id", "model", "exit_code", "duration_ms",
               "session_id", "has_result", "is_error", "result_path", "status_path", "jsonl_path", "worktree_path")}
    summary["state"] = final["derived_state"]
    if final.get("outcome") is not None:
        summary["outcome"] = final["outcome"]
    if result_error:
        summary["result_extract_error"] = result_error
    _history(_safe(final, ctx["cfg"].secrets))
    return {"run": summary, "status": final}, code


def run(args) -> tuple[dict[str, Any], int]:
    ratio = _validate_args(args)
    ctx = _prepare_run(args, ratio)
    ctx["args"] = args
    ctx["quiet"] = bool(getattr(args, "quiet", False))
    ctx["drift_overridden"] = False
    plan, driver, directory = ctx["plan"], ctx["driver"], ctx["directory"]
    merged_path = ctx["merged_path"]
    if _needs_inline_prompt_file(plan, ctx["skills"], driver):
        ctx["spec"] = driver.build_spec(ExecutionPlan(
            carrier=plan.carrier, mode=plan.mode, slug=plan.slug, out_dir=plan.out_dir, model=plan.model,
            prompt_file=str(merged_path), prompt_text="", cwd=plan.cwd, reasoning_effort=plan.reasoning_effort,
            max_turns=plan.max_turns, resume_session_id=plan.resume_session_id, json_schema=plan.json_schema,
            timeout_seconds=plan.timeout_seconds, extra_env=dict(plan.extra_env)))
        ctx["spec"]["preview_prompt_file"] = True
    if args.dry_run:
        payload = {"dry_run": True, "model_id": ctx["model_id"], "model": plan.model, "carrier": plan.carrier,
                   "skills": [{"name": item.name, "path": str(item.path)} for item in ctx["skills"]],
                   "dir": str(directory), "spec": ctx["spec"]}
        if ctx["spec"].pop("preview_prompt_file", False):
            payload["planned_prompt_file"] = str(merged_path)
        return payload, 0
    directory.mkdir(parents=True, exist_ok=True)
    status_path = directory / f"{args.slug}.jsonl.status.json"
    jsonl_path = directory / f"{args.slug}.jsonl"
    stderr_path = directory / f"{args.slug}.jsonl.stderr.log"
    for old in (jsonl_path, stderr_path, directory / f"{args.slug}.debug.log"):
        old.unlink(missing_ok=True)
    if ctx["skills"]:
        merge_skills_into_prompt(ctx["prompt_text"], ctx["skills"], merged_path)
        plan.prompt_file, plan.prompt_text = str(merged_path), ""
        ctx["spec"] = driver.build_spec(plan)
    elif _needs_inline_prompt_file(plan, [], driver):
        atomic_write_text(merged_path, plan.prompt_text)
        plan.prompt_file, plan.prompt_text = str(merged_path), ""
        ctx["spec"] = driver.build_spec(plan)
    status_path.unlink(missing_ok=True)
    started = time.monotonic()
    started_at = _now()
    version, drift_status = None, "unknown"
    primary_harness = ctx["model_cfg"].get("harness") or plan.carrier
    status = initial_sidecar(plan, {
        "jsonl_path": str(jsonl_path), "status_path": str(status_path), "stderr_path": str(stderr_path),
        "debug_path": str(directory / f"{args.slug}.debug.log"),
    }, run_id=args.slug, model_id=ctx["model_id"], mode=plan.mode, wrapper_pid=os.getpid(), pid=None,
        exited=False, started_at=started_at, last_event_at=started_at, last_heartbeat_at=started_at,
        last_progress_at=started_at, worktree_path=None, thinking=_empty_thinking(),
        reasoning_effort=plan.reasoning_effort or None,
        primary_harness=primary_harness,
        fallback_used=bool(plan.carrier != primary_harness),
        task_summary=redact_text(str(getattr(args, "task_summary", "") or "").strip(), ctx["cfg"].secrets)[:300] or None,
        skills=[item.name for item in ctx["skills"]],
        log_bytes={"jsonl": 0, "stderr": 0}, timeout_seconds=plan.timeout_seconds,
        soft_timeout_ratio=ratio, soft_timeout_warned=False, soft_timeout_at=None,
        soft_timeout_delivery="sidecar+stderr+wait-alert" if ratio > 0 else "disabled",
        carrier_version=version, drift_status=drift_status, drift_overridden=ctx["drift_overridden"])
    write_status(status_path, status, ctx["cfg"].secrets)
    ctx["status"] = status
    if not ctx["quiet"]:
        _emit_progress(args.slug, status, started, ctx["cfg"].secrets, state="STARTING")
    process = None
    worktree_path = None
    initial_head = None
    timed_out = False
    execution_failed = False
    try:
        process, worktree_path, initial_head = _prepare_worktree(ctx, status)
        started = time.monotonic()
        status.update({key: value for key, value in ctx.get("drift_info", {}).items() if key != "drift_detail"})
        status["drift_overridden"] = ctx["drift_overridden"]
        write_status(status_path, status, ctx["cfg"].secrets)
        pump = _StreamPump(process, ctx, status, status_path, started, jsonl_path, stderr_path)
        pump.start()
        timed_out = _supervise_process(process, pump, plan.timeout_seconds, driver)
        _refresh_thinking(status)
        status["carrier_exit_code"] = process.returncode
    except RunnerError as exc:
        execution_failed = True
        status.update({key: value for key, value in ctx.get("drift_info", {}).items() if key != "drift_detail"})
        status["drift_overridden"] = ctx["drift_overridden"]
        if process is not None:
            _terminate(process)
        status.update({"last_error": redact_text(str(exc), ctx["cfg"].secrets), "carrier_exit_code": 5})
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
        execution_failed = True
        if process is not None:
            _terminate(process)
        status.update({"last_error": redact_text(str(exc), ctx["cfg"].secrets), "carrier_exit_code": 5})
    finally:
        staged_prompt = ctx.get("staged_prompt_path")
        if isinstance(staged_prompt, Path):
            staged_prompt.unlink(missing_ok=True)
            try:
                staged_prompt.parent.rmdir()
            except OSError:
                pass
        worktree_path = ctx.get("worktree_path", worktree_path)
        if (worktree_path is not None and worktree_path.exists() and execution_failed and process is None
                and _worktree_is_clean(worktree_path)):
            removed = subprocess.run(["git", "worktree", "remove", "--force", str(worktree_path)], cwd=Path(plan.cwd or ".").resolve(),
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            if removed.returncode == 0 and not worktree_path.exists():
                status["worktree_path"] = None
                status["worktree_cleanup_reason"] = "startup_failed_clean"
    return _finalize_run(ctx, status, process, timed_out, execution_failed, started, worktree_path, initial_head)


def _emit_soft_timeout(slug: str, status: dict[str, Any], started: float, secrets: list[str], *,
                       timeout: float, threshold: float, live_result: bool | None) -> None:
    delivery = ("live_request=unsupported note=当前载体不支持运行中实时注入，未向子代理注入任何指令，进程继续运行" if live_result is None else
                "live_request=sent note=已请求子代理收尾，进程继续运行" if live_result else
                "live_request=rejected note=实时收尾请求未送达，未向子代理注入任何指令，进程继续运行")
    print(redact_text(f"[subagent-dispatch] {slug} SOFT_TIMEOUT elapsed={max(0, int(time.monotonic()-started))}s threshold={threshold:g}s timeout={timeout:g}s at={status.get('soft_timeout_at')} {delivery}", secrets), file=sys.stderr, flush=True)


def _emit_progress(slug: str, status: dict[str, Any], started: float, secrets: list[str], *, state: str | None = None) -> None:
    current = state or str(status.get("derived_state") or "RUNNING")
    thinking = status.get("thinking") if isinstance(status.get("thinking"), dict) else {}
    turns = status.get("num_turns") if status.get("num_turns") is not None else status.get("assistant_turn_count", 0)
    print(redact_text(f"[subagent-dispatch] {slug} {current} events={status.get('event_count', 0)} turns={turns} elapsed={max(0, int(time.monotonic()-started))}s think={thinking.get('current_seconds', 0)}s/{thinking.get('current_chunks', 0)}c", secrets), file=sys.stderr, flush=True)


def _env(items: list[str]) -> dict[str, str]:
    result = {}
    for item in items:
        if "=" not in item:
            raise RunnerError("--env 必须为 KEY=VALUE")
        key, value = item.split("=", 1)
        result[key.strip()] = value
    return result
