"""Read-only configuration, UGW, carrier, and authentication diagnostics."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lib.baselines import baseline_for, carrier_ids, load_baselines
from lib.config import ConfigError, load_config
from lib.drivers import DependencyError, command_line, resolve_executable
from lib.profiles import ProfileError, resolve_models
from lib.redact import redact_text
from lib.registry import resolve_binary
from lib.versions import classify_drift, in_range, parse_version, read_snapshot, snapshot_path, write_snapshot


class DoctorError(RuntimeError):
    def __init__(self, message: str, code: int = 5):
        super().__init__(message)
        self.code = code


_PROBE_CACHE: dict[tuple[str, str], tuple[int, str]] = {}


def is_supported_tianshu_node(version_text: str) -> bool:
    baseline = baseline_for(load_baselines(), "tianshu")
    requirement = next((check["spec"] for check in baseline.get("runtime_checks", []) if check.get("kind") == "node_version"), "")
    return in_range(parse_version(version_text), requirement)


def _run_local(argv: list[str]) -> subprocess.CompletedProcess[str]:
    kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL, "capture_output": True, "text": True,
        "encoding": "utf-8", "errors": "replace", "timeout": 5,
        "shell": False, "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(argv, **kwargs)


def probe_carrier_version(carrier: str, binary_path: str, baseline: dict[str, Any]) -> str:
    key = (carrier, binary_path)
    if key not in _PROBE_CACHE:
        try:
            probe = baseline.get("version_probe", {"args": ["--version"]})
            result = _run_local(command_line(resolve_executable(binary_path, *probe.get("args", ["--version"]))))
            text = (result.stdout or result.stderr or "").strip() if result.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError, DependencyError):
            text = ""
        _PROBE_CACHE[key] = (0 if text else 1, text)
    return _PROBE_CACHE[key][1]


def probe_carrier_help_flags(carrier: str, binary_path: str, baseline: dict[str, Any]) -> list[str] | None:
    key = (carrier, binary_path)
    if key + ("help",) not in _PROBE_CACHE:
        try:
            probe = baseline.get("help_probe", {"args": ["--help"]})
            result = _run_local(command_line(resolve_executable(binary_path, *probe.get("args", ["--help"]))))
            text = (result.stdout or result.stderr or "").strip() if result.returncode == 0 else ""
            text = re.sub(r"\x1b\[[0-9;]*m", "", text)
            flags = sorted(set(re.findall(r"(?<!\w)--?[A-Za-z][A-Za-z0-9-]*", text))) if text else None
        except (OSError, subprocess.SubprocessError, DependencyError):
            flags = None
        _PROBE_CACHE[key + ("help",)] = (0 if flags else 1, "\n".join(flags or []))
    cached = _PROBE_CACHE[key + ("help",)]
    return cached[1].splitlines() if cached[0] == 0 else None


def _resolve_tianshu_node(tianshu_binary: str | None) -> str | None:
    if tianshu_binary:
        sibling = Path(tianshu_binary).parent / ("node.exe" if os.name == "nt" else "node")
        if sibling.is_file():
            return str(sibling)
    return shutil.which("node")


def _runtime_check(harness: str, binary: str | None, check: dict[str, Any]) -> dict[str, Any]:
    name = f"runtime:{harness}-node" if check.get("kind") == "node_version" else f"runtime:{harness}"
    if check.get("kind") != "node_version":
        return {"name": name, "ok": False, "detail": "未知运行时检查"}
    node_bin = _resolve_tianshu_node(binary)
    requirement = str(check.get("spec", ""))
    if not node_bin:
        return {"name": name, "ok": False, "path": None, "detail": f"未找到 Node.js；{harness} 需要 {requirement}"}
    try:
        result = _run_local([node_bin, "-v"])
        version = (result.stdout or result.stderr or "").strip().splitlines()[0] if (result.stdout or result.stderr or "").strip() else ""
        supported = result.returncode == 0 and in_range(parse_version(version), requirement)
        return {"name": name, "ok": supported, "path": node_bin, "version": version,
                "detail": "" if supported else f"检测到 Node.js {version or '(未知版本)'}（{node_bin}），不满足 {harness} 要求的 {requirement}"}
    except (OSError, subprocess.SubprocessError) as exc:
        return {"name": name, "ok": False, "path": node_bin, "detail": f"Node.js 版本探测失败（{exc}）；需要 {requirement}"}


def _version_check(carrier: str, binary: str | None, baseline: dict[str, Any], cfg: Any) -> dict[str, Any]:
    mode = cfg.harnesses.get(carrier, {}).get("version_policy", {}).get("mode", "warn")
    if mode == "off":
        return {"name": f"version:{carrier}", "ok": True, "path": binary, "version": None,
                "carrier_version": None, "tested_range": baseline["tested_range"], "drift_status": "unknown",
                "missing_flags": [], "reasons": [], "skipped": True}
    if not binary:
        return {"name": f"version:{carrier}", "ok": False, "version": None, "carrier_version": None,
                "tested_range": baseline["tested_range"], "drift_status": "unknown",
                "missing_flags": [], "reasons": ["binary_missing"]}
    version = probe_carrier_version(carrier, binary, baseline)
    flags = probe_carrier_help_flags(carrier, binary, baseline)
    status, reasons = classify_drift(version, baseline, flags)
    missing = [] if flags is None else sorted(set(baseline.get("required_flags", [])) - set(flags))
    ok = status == "in_baseline" or (mode == "warn" and status in {"unverified", "unknown"})
    return {"name": f"version:{carrier}", "ok": ok, "path": binary, "version": version,
            "carrier_version": version, "tested_range": baseline["tested_range"], "drift_status": status,
            "missing_flags": missing, "reasons": reasons}


def _cleanup_smoke_worktree(worktree_path: str | None, cwd: str) -> bool:
    if not worktree_path:
        return False
    path = Path(worktree_path).expanduser().resolve()
    expected_root = Path(cwd).expanduser().resolve() / ".worktrees"
    if path.parent != expected_root or not path.name.startswith("verify-smoke-") or not path.exists():
        return False
    result = subprocess.run(
        ["git", "worktree", "remove", "--force", str(path)], cwd=cwd,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=15, check=False,
    )
    return result.returncode == 0 and not path.exists()


def doctor(check_drift: bool = False, smoke: bool = False, carrier: str = "", model: str = "") -> tuple[dict[str, Any], int]:
    try:
        cfg = load_config()
    except ConfigError as exc:
        raise DoctorError(str(exc), 2) from exc
    try:
        profiles = resolve_models(cfg, offline=check_drift)
    except ProfileError as exc:
        raise DoctorError(str(exc), 5) from exc
    checks: list[dict[str, Any]] = [{"name": "ugw-profiles", "ok": True}]
    checked_at = datetime.now(timezone.utc).isoformat()
    harness_set: set[str] = set()
    for item in cfg.models.values():
        harness_set.add(item["harness"])
        if item.get("fallback_harness"):
            harness_set.add(item["fallback_harness"])
    harnesses = sorted(harness_set)
    if check_drift:
        harnesses = sorted(set(harnesses) | set(carrier_ids()))
        if carrier:
            harnesses = [carrier]
        if model:
            if model not in cfg.models:
                raise DoctorError(f"模型未在本地配置中绑定: {model}", 2)
            harnesses = sorted({cfg.models[model]["harness"], *([cfg.models[model]["fallback_harness"]] if cfg.models[model].get("fallback_harness") else [])})
    data = load_baselines()
    resolved: dict[str, str | None] = {}
    for harness in harnesses:
        binary = resolve_binary(harness, shutil.which)
        resolved[harness] = binary
        checks.append({"name": f"binary:{harness}", "ok": binary is not None, "path": binary})
        from lib.drivers import get_driver
        for runtime in get_driver(harness).runtime_checks():
            checks.append(_runtime_check(harness, binary, runtime))
    version_records: dict[str, Any] = {}
    if check_drift:
        for harness in harnesses:
            check = _version_check(harness, resolved[harness], baseline_for(data, harness), cfg)
            checks.append(check)
            version_records[harness] = {"path": check.get("path"), "version": check["version"],
                                       "carrier_version": check.get("carrier_version", check["version"]),
                                       "tested_range": check["tested_range"], "drift_status": check["drift_status"],
                                       "missing_flags": check["missing_flags"], "reasons": check["reasons"],
                                       **({"skipped": True} if check.get("skipped") else {})}
            if check.get("path"):
                try:
                    stat = os.stat(check["path"])
                    version_records[harness].update({"mtime_ns": stat.st_mtime_ns, "size": stat.st_size})
                except OSError:
                    pass
        try:
            old = read_snapshot(snapshot_path())
        except (OSError, ValueError):
            old = {}
        changes = []
        previous = old.get("carriers", {}) if isinstance(old.get("carriers", {}), dict) else {}
        for name, record in version_records.items():
            before = previous.get(name, {})
            changed_fields = sorted(key for key in set(record) | set(before) if record.get(key) != before.get(key)) if isinstance(before, dict) else ["new"]
            if changed_fields:
                changes.append({"carrier": name, "changed_fields": changed_fields})
        write_snapshot(snapshot_path(), {"schema_version": 1, "checked_at": checked_at, "carriers": version_records})
        if changes:
            checks.append({"name": "drift:snapshot-changed", "ok": True, "detail": "已更新本地载体版本快照"})
    for model_id, item in cfg.models.items():
        command = item.get("auth_check") or []
        if command:
            try:
                result = subprocess.run(command_line(resolve_executable(command[0], *command[1:])), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, shell=False, check=False)
                ok = result.returncode == 0
                detail = redact_text((result.stderr or result.stdout)[-500:], cfg.secrets)
            except (OSError, subprocess.SubprocessError, DependencyError) as exc:
                ok, detail = False, redact_text(str(exc), cfg.secrets)
            checks.append({"name": f"auth:{model_id}", "ok": ok, "detail": detail})
    ok = all(check["ok"] for check in checks)
    payload: dict[str, Any] = {"ok": ok, "checks": checks, "models": profiles["models"], "warnings": [*cfg.warnings, *profiles["warnings"]]}
    if check_drift:
        payload["carriers"] = version_records
        payload["snapshot_diff"] = changes
        payload["checked_at"] = checked_at
    if smoke:
        smoke_results = []
        targets = [carrier] if carrier else ([model] if model else list(cfg.models))
        for target in targets:
            from argparse import Namespace
            from lib.runner import run
            model_id = target if target in cfg.models else target
            if target in cfg.models:
                harness = cfg.models[target]["harness"]
            else:
                harness = target
                model_id = next((key for key, item in cfg.models.items() if item["harness"] == harness), "")
            if not model_id:
                raise DoctorError(f"无法为载体 {harness} 选择模型", 2)
            args = Namespace(model=model_id, mode="A2" if harness == "tianshu" else "A1", slug=f"smoke-{harness}",
                             dir=str(snapshot_path().parent / "smoke" / harness), skill=[], no_skill=True,
                             list_skills=False, dry_run=False, allow_dirty=True, allow_drift=True,
                             prompt_file="", prompt_text="Reply with exactly OK and no other text.", cwd=os.getcwd(),
                             reasoning_effort="", max_turns=1, resume="", json_schema="", timeout_seconds=60,
                             env=[], quiet=True, soft_timeout_ratio=0.8, thinking_stall_seconds=60,
                             thinking_stall_chunks=1000, log_bytes_limit=268435456)
            worktree_path: str | None = None
            if harness == "tianshu":
                worktree_path = str(Path(args.cwd) / ".worktrees" / f"verify-{args.slug}")
            result = None
            try:
                result, code = run(args)
                result["status"]["smoke"] = True
                worktree_path = result["status"].get("worktree_path")
                from lib.runner import write_status
                write_status(Path(result["status"]["status_path"]), result["status"], cfg.secrets)
                smoke_results.append({"carrier": harness, "model_id": model_id, "ok": code == 0 and result["status"]["derived_state"] == "DONE_OK", "exit_code": code, "status_path": result["status"]["status_path"]})
            finally:
                cleaned = _cleanup_smoke_worktree(worktree_path, args.cwd)
                if cleaned and result is not None:
                    result["status"]["worktree_path"] = None
                    result["status"]["smoke_worktree_cleaned"] = True
                    from lib.runner import write_status
                    write_status(Path(result["status"]["status_path"]), result["status"], cfg.secrets)
                if worktree_path and Path(worktree_path).exists() and smoke_results:
                    smoke_results[-1]["ok"] = False
                    smoke_results[-1]["cleanup_error"] = "smoke worktree 清理失败"
        payload["smoke"] = smoke_results
        ok = ok and all(item["ok"] for item in smoke_results)
    return payload, 0 if ok else 5
