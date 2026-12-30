"""SwanLab 实时流式跟踪、自动门禁单步同步与只读诊断。"""

from __future__ import annotations

import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

from . import run_ctx
from .env_profile import SecretProvider, detect_swanlab_credentials
from .guards import (
    PreconditionError,
    UsageError,
    atomic_write_json,
    canonical_json_sha256,
    find_secret_findings,
    fsync_directory,
    redact_absolute_paths,
    redact_text,
    scan_object_for_secrets,
)

SYNC_DIRNAME = "sync"
RECEIPTS_FILENAME = "receipts.jsonl"
RECEIPTS_MIRROR_FILENAME = "sync_receipts.jsonl"
SWANLAB_DIRNAME = "swanlab"
LEGACY_OFFLINE_DIRNAME = "swanlab_offline"
SWANLAB_CONFIG_FILENAME = "swanlab_config.json"
CONTRACT_INIT_CONFIG_FILENAME = "contract_init_config.json"
OFFLINE_CONFIG_FILENAME = "offline_config.json"
SIDE_CAR_FILENAMES = {
    SWANLAB_CONFIG_FILENAME,
    CONTRACT_INIT_CONFIG_FILENAME,
    OFFLINE_CONFIG_FILENAME,
}
VALID_MODES = ("online", "offline", "local", "disabled")
DEFAULT_MODE = "online"
DEFAULT_SWANLAB_TIMEOUT = 600.0
TEXT_SCAN_SUFFIXES = {".json", ".jsonl", ".txt", ".log", ".yaml", ".yml", ".md", ".csv"}
MAX_SCAN_FILE_BYTES = 2 * 1024 * 1024


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime | None = None) -> str:
    return (moment or _now()).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sync_dir(exp_root: Path) -> Path:
    return Path(exp_root) / SYNC_DIRNAME


def receipts_path(exp_root: Path) -> Path:
    return sync_dir(exp_root) / RECEIPTS_FILENAME


def receipts_mirror_path(exp_root: Path) -> Path:
    return sync_dir(exp_root) / RECEIPTS_MIRROR_FILENAME


def default_mode() -> str:
    return DEFAULT_MODE


def _validate_mode(mode: str) -> str:
    if mode not in VALID_MODES:
        raise UsageError(f"swanlab mode 必须为 {', '.join(VALID_MODES)}")
    return mode


def _config(exp_root: Path, config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return dict(config or run_ctx.load_contract_config(exp_root))


def _swanlab_config(exp_root: Path) -> dict[str, Any]:
    cfg = _config(exp_root)
    value = cfg.get("swanlab")
    return dict(value) if isinstance(value, Mapping) else {}


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _tags(record: Mapping[str, Any], run_kind: str) -> list[str]:
    tags = [str(item) for item in (record.get("tags") or []) if str(item).strip()]
    for tag in (f"kind:{run_kind}", f"node:{record.get('node_id') or 'local'}", f"prereg:{record.get('prereg_version') or 'unknown'}"):
        if tag not in tags:
            tags.append(tag)
    return tags


def prepare_swanlab_run(
    exp_root: Path,
    run_id: str,
    *,
    run_kind: str,
    output_dir: Path,
    prereg: Mapping[str, Any],
    run_record: Mapping[str, Any],
    effective_params: Mapping[str, Any],
    config: Mapping[str, Any] | None = None,
    requested_mode: str | None = None,
    secret_provider: SecretProvider | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """创建 SwanLab 日志目录与初始化元数据，并解析实际运行模式。"""
    exp_root = Path(exp_root)
    cfg = _config(exp_root, config)
    options = _swanlab_config_from(cfg)
    requested = _validate_mode(requested_mode or options.get("mode") or DEFAULT_MODE)
    provider = secret_provider or SecretProvider()
    fallback_reason: str | None = None
    if requested == "online":
        credentials = detect_swanlab_credentials(
            secret_provider=provider, environ=provider.environ, exp_root=exp_root
        )
        if credentials["authenticated"]:
            effective = "online"
            sync_status = "online_ready"
        elif options.get("fallback_to_offline", True):
            effective = "offline"
            sync_status = "not_synced"
            fallback_reason = "credentials_unavailable"
        else:
            raise PreconditionError(
                "SwanLab 凭据不可用，拒绝以严格 online 模式创建运行",
                code="SECRET_UNAVAILABLE",
            )
    elif requested in {"offline", "local"}:
        effective, sync_status = requested, "not_synced"
    else:
        effective, sync_status = "disabled", "disabled"

    swanlab_dir = Path(output_dir) / SWANLAB_DIRNAME
    swanlab_dir.mkdir(parents=True, exist_ok=True)
    findings = scan_object_for_secrets(dict(effective_params))
    if findings:
        raise PreconditionError("有效参数包含明文秘密，拒绝写入 SwanLab 初始化配置", code="SECRET_DETECTED")
    init_payload: dict[str, Any] = {
        **dict(effective_params),
        "exp_contract": {
            "run_id": run_id,
            "exp_slug": run_record.get("exp_slug"),
            "run_kind": run_kind,
            "node_id": run_record.get("node_id"),
            "prereg_version": run_record.get("prereg_version"),
            "prereg_sha256": run_record.get("prereg_sha256"),
            "spec_sha256": run_record.get("spec_sha256"),
            "git_commit": run_record.get("git_commit"),
            "git_dirty": run_record.get("git_dirty"),
            "env_profile_sha256": run_record.get("env_profile_sha256"),
            "seed": run_record.get("seed"),
        },
    }
    atomic_write_json(swanlab_dir / CONTRACT_INIT_CONFIG_FILENAME, init_payload)
    project = options.get("project") or cfg.get("project") or run_record.get("project")
    payload = {
        "schema_version": 2,
        "run_id": run_id,
        "requested_mode": requested,
        "effective_mode": effective,
        "fallback_reason": fallback_reason,
        "project": project,
        "workspace": options.get("workspace"),
        "api_host": options.get("api_host"),
        "web_host": options.get("web_host"),
        "experiment_name": run_id,
        "group": run_record.get("exp_slug"),
        "job_type": run_kind,
        "tags": _tags(run_record, run_kind),
        "log_dir": str(swanlab_dir.resolve()),
        "swanlab_run_id": None,
        "created_at_utc": _iso(now),
    }
    atomic_write_json(swanlab_dir / SWANLAB_CONFIG_FILENAME, payload)
    if effective in {"offline", "local"} and not (swanlab_dir / OFFLINE_CONFIG_FILENAME).exists():
        atomic_write_json(swanlab_dir / OFFLINE_CONFIG_FILENAME, {"schema_version": 2, "mode": effective, "created_at_utc": _iso(now)})
    return {
        "swanlab_mode": effective,
        "swanlab_requested_mode": requested,
        "swanlab_fallback_reason": fallback_reason,
        "swanlab_dir": swanlab_dir.relative_to(exp_root).as_posix(),
        "swanlab_run_id": None,
        "sync_status": sync_status,
        "config": payload,
    }


def _swanlab_config_from(cfg: Mapping[str, Any]) -> dict[str, Any]:
    value = cfg.get("swanlab")
    return dict(value) if isinstance(value, Mapping) else {}


def _run_swanlab_paths(exp_root: Path, run_id: str) -> tuple[Path, Path, dict[str, Any]]:
    _, output_dir, _ = run_ctx.find_run_dir(exp_root, run_id)
    config_path = output_dir / SWANLAB_DIRNAME / SWANLAB_CONFIG_FILENAME
    return output_dir / SWANLAB_DIRNAME, output_dir, _read_json(config_path)


def build_swanlab_env(
    exp_root: Path,
    run_id: str,
    *,
    resume: bool = False,
    include_secrets: bool = False,
    swanlab_id: str | None = None,
    swanlab_mode: str | None = None,
    secret_provider: SecretProvider | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """构建 SwanLab SDK >= 0.8 环境变量；密钥仅在显式授权时注入子进程。"""
    exp_root = Path(exp_root)
    run_ctx_mod = run_ctx
    state = run_ctx_mod.load_run_state(exp_root, run_id)
    if state.get("void_marker"):
        raise PreconditionError("运行已作废，拒绝构建 SwanLab 环境", code="RUN_VOIDED")
    record = state["run_record"]
    log_dir, _, recorded = _run_swanlab_paths(exp_root, run_id)
    cfg = _config(exp_root, config)
    options = _swanlab_config_from(cfg)
    mode = _validate_mode(swanlab_mode or recorded.get("effective_mode") or record.get("swanlab_mode") or options.get("mode") or DEFAULT_MODE)
    fallback_reason: str | None = None
    if mode == "online":
        credentials = detect_swanlab_credentials(
            secret_provider=secret_provider,
            environ=(secret_provider.environ if secret_provider else os.environ),
            exp_root=exp_root,
        )
        if not credentials["authenticated"] and not options.get("fallback_to_offline", True):
            raise PreconditionError("SwanLab 凭据不可用，拒绝严格 online 模式", code="SECRET_UNAVAILABLE")
        if not credentials["authenticated"]:
            mode = "offline"
            fallback_reason = "credentials_unavailable"
    project = options.get("project") or cfg.get("project") or record.get("project")
    workspace = options.get("workspace") or recorded.get("workspace")
    api_host = options.get("api_host") or recorded.get("api_host")
    web_host = options.get("web_host") or recorded.get("web_host")
    tags = _tags(record, state["run_kind"])
    env: dict[str, str] = {
        "SWANLAB_MODE": mode,
        "SWANLAB_LOG_DIR": str(log_dir.resolve()),
        "SWANLAB_EXPERIMENT_NAME": run_id,
        "SWANLAB_EXPERIMENT_GROUP": str(record.get("exp_slug") or ""),
        "SWANLAB_EXPERIMENT_JOB_TYPE": state["run_kind"],
        "SWANLAB_EXPERIMENT_TAGS": ",".join(tags),
        "EXP_CONTRACT_ROOT": str(exp_root.resolve()),
        "EXP_CONTRACT_RUN_ID": run_id,
        "EXP_CONTRACT_OUTPUT_DIR": str(state["output_dir"].resolve()),
        "EXP_CONTRACT_SWANLAB_CONFIG": str((log_dir / SWANLAB_CONFIG_FILENAME).resolve()),
    }
    for key, value in (
        ("SWANLAB_PROJECT_NAME", project),
        ("SWANLAB_WORKSPACE", workspace),
        ("SWANLAB_API_HOST", api_host),
        ("SWANLAB_WEB_HOST", web_host),
    ):
        if value:
            env[key] = str(value)
    effective_id = swanlab_id or record.get("swanlab_run_id") or recorded.get("swanlab_run_id")
    if resume and effective_id:
        env["SWANLAB_RUN_ID"] = str(effective_id)
        env["SWANLAB_RUN_RESUME"] = "must"
    if include_secrets:
        provider = secret_provider or SecretProvider()
        value = provider.get("SWANLAB_API_KEY")
        if value:
            env["SWANLAB_API_KEY"] = value
    return {
        "env": env,
        "effective_mode": mode,
        "fallback_reason": fallback_reason,
        "log_dir": str(log_dir.resolve()),
        "swanlab_run_id": effective_id,
    }


def _append_receipt(exp_root: Path, receipt: Mapping[str, Any]) -> None:
    directory = sync_dir(exp_root)
    directory.mkdir(parents=True, exist_ok=True)
    line = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    with run_ctx.file_lock(directory / ".receipts.lock", purpose="sync_receipt", node_id=str(receipt.get("node_id") or "local")):
        for path in (receipts_path(exp_root), receipts_mirror_path(exp_root)):
            with path.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(line + "\n")
                stream.flush()
                os.fsync(stream.fileno())
    fsync_directory(directory)


def read_receipts(exp_root: Path) -> list[dict[str, Any]]:
    path = receipts_path(exp_root)
    if not path.is_file():
        return []
    result: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return result
    for raw in lines:
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if isinstance(value, dict):
            result.append(value)
    return result


def _extract_remote_url(stdout: str) -> str | None:
    match = re.search(r"https?://[^\s\"'<>]+", stdout or "")
    if not match:
        return None
    try:
        parts = urlsplit(match.group(0))
        host = parts.hostname or ""
        netloc = host + (f":{parts.port}" if parts.port else "")
        return urlunsplit((parts.scheme, netloc, parts.path, "", "")) if host else None
    except ValueError:
        return None


def _classify_failure(returncode: int, stderr: str, stdout: str) -> str:
    combined = f"{stderr}\n{stdout}".lower()
    markers = ("auth", "401", "403", "forbidden", "unauthorized", "permission", "policy", "invalid", "rejected", "quota", "too many")
    return "failed_policy" if any(marker in combined for marker in markers) else "failed_network"


def _redacted_error(stderr: str, stdout: str, extra: str = "") -> str:
    text = redact_text(redact_absolute_paths("\n".join(part for part in (extra, stderr, stdout) if part)))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())[:800]


def _scrub_verbatim_secret(text: str, api_key: str | None) -> str:
    return text.replace(api_key, "<REDACTED>") if api_key else text


def _default_runner(command: list[str], env: Mapping[str, str], cwd: Path, timeout: float) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(command, env=dict(env), cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {timeout}s"
    except OSError:
        return 127, "", "exec error"
    stdout = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else str(proc.stdout or "")
    stderr = proc.stderr.decode("utf-8", errors="replace") if isinstance(proc.stderr, bytes) else str(proc.stderr or "")
    return proc.returncode, stdout, stderr


def _sync_event(exp_root: Path, run_id: str, event_type: str, status: str, *, receipt_id: str | None = None, swanlab_id: str | None = None, error: str | None = None) -> None:
    state = run_ctx.load_run_state(exp_root, run_id)
    projection = state["projection"]
    event = run_ctx.new_event(event_type, node_id=str(projection.get("node_id") or "local"))
    event.update({
        "run_id": run_id,
        "node_id": projection.get("node_id"),
        "exp_slug": projection.get("exp_slug"),
        "run_kind": projection.get("run_kind"),
        "status": projection.get("status"),
        "sync_status": status,
        "sync_receipt_id": receipt_id,
        "swanlab_run_id": swanlab_id,
        "error_redacted": error,
    })
    run_ctx.append_index_event(exp_root, event)


def _persist_swanlab_id(exp_root: Path, run_id: str, value: str | None) -> None:
    if not value:
        return
    run_dir, output_dir, _ = run_ctx.find_run_dir(exp_root, run_id)
    record_path = run_dir / "run_record.json"
    config_path = output_dir / SWANLAB_DIRNAME / SWANLAB_CONFIG_FILENAME
    record = _read_json(record_path)
    recorded = _read_json(config_path)
    if record.get("swanlab_run_id") not in {None, value} or recorded.get("swanlab_run_id") not in {None, value}:
        raise PreconditionError("检测到 SwanLab run id 冲突，拒绝覆盖", code="SWANLAB_RUN_ID_CONFLICT")
    record["swanlab_run_id"] = value
    recorded["swanlab_run_id"] = value
    atomic_write_json(record_path, record)
    atomic_write_json(config_path, recorded)


def _detect_swanlab_id(stdout: str, log_dir: Path) -> str | None:
    match = re.search(r"/runs/([A-Za-z0-9_-]+)", stdout or "")
    if match:
        return match.group(1)
    if log_dir.is_dir():
        runs = sorted(path for path in log_dir.glob("run-*") if path.is_dir())
        if runs:
            return runs[-1].name[4:]
    return None


def exec_with_swanlab(
    exp_root: Path,
    run_id: str,
    command: Sequence[str],
    *,
    resume: bool = False,
    swanlab_id: str | None = None,
    finish_on_exit: bool = False,
    timeout_seconds: float = DEFAULT_SWANLAB_TIMEOUT,
    swanlab_mode: str | None = None,
    secret_provider: SecretProvider | None = None,
    runner: Callable[[list[str], Mapping[str, str], Path, float], tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    """在契约环境中执行训练进程，并记录实时同步终态。"""
    exp_root = Path(exp_root)
    state = run_ctx.load_run_state(exp_root, run_id)
    if state.get("void_marker"):
        raise PreconditionError("运行已作废，拒绝执行", code="RUN_VOIDED")
    args = list(command)
    while args and args[0] == "--":
        args.pop(0)
    if not args:
        raise UsageError("exec 需要提供训练命令")
    built = build_swanlab_env(exp_root, run_id, resume=resume, swanlab_id=swanlab_id, swanlab_mode=swanlab_mode, include_secrets=True, secret_provider=secret_provider)
    child_env = {**dict(os.environ), **built["env"]}
    injected_key = child_env.get("SWANLAB_API_KEY")
    mode = built["effective_mode"]
    log_dir = Path(built["log_dir"])
    if mode == "online":
        _sync_event(exp_root, run_id, "sync_streaming", "streaming")
    returncode, stdout, stderr = (runner or _default_runner)(args, child_env, exp_root, float(timeout_seconds))
    stdout = _scrub_verbatim_secret(stdout, injected_key)
    stderr = _scrub_verbatim_secret(stderr, injected_key)
    detected = _detect_swanlab_id(stdout, log_dir)
    _persist_swanlab_id(exp_root, run_id, detected)
    receipt: dict[str, Any] | None = None
    if mode == "online":
        started = _iso()
        receipt = {
            "schema_version": 1,
            "receipt_id": f"rcpt-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}",
            "run_id": run_id,
            "node_id": state["run_record"].get("node_id"),
            "mode": "online",
            "status": "synced" if returncode == 0 else _classify_failure(returncode, stderr, stdout),
            "started_at_utc": started,
            "finished_at_utc": _iso(),
            "swanlab_run_id": detected or swanlab_id,
            "remote_url": _extract_remote_url(stdout),
            "error_redacted": None if returncode == 0 else _redacted_error(stderr, stdout, f"exit={returncode}"),
        }
        _append_receipt(exp_root, receipt)
        _sync_event(exp_root, run_id, "sync_completed" if returncode == 0 else "sync_failed", receipt["status"], receipt_id=receipt["receipt_id"], swanlab_id=receipt["swanlab_run_id"], error=receipt["error_redacted"])
    if finish_on_exit:
        run_ctx.finish_run(exp_root, run_id, status="succeeded" if returncode == 0 else "failed", error_redacted=None if returncode == 0 else _redacted_error(stderr, stdout, f"exit={returncode}"))
    return {
        "ok": returncode == 0,
        "run_id": run_id,
        "returncode": returncode,
        "effective_mode": mode,
        "swanlab_run_id": detected or swanlab_id,
        "remote_url": _extract_remote_url(stdout),
        "receipt": receipt,
        "stdout": _redacted_error("", stdout),
        "stderr": _redacted_error(stderr, ""),
    }


def _scan_swanlab_dir(log_dir: Path, record: Mapping[str, Any], projection: Mapping[str, Any]) -> dict[str, Any]:
    categories: dict[str, int] = {}
    scanned = 0
    payloads: list[tuple[str, str]] = []
    if log_dir.is_dir():
        for path in sorted(log_dir.rglob("*")):
            if not path.is_file():
                continue
            try:
                if path.stat().st_size > MAX_SCAN_FILE_BYTES or path.suffix.lower() not in TEXT_SCAN_SUFFIXES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            scanned += 1
            payloads.append((path.relative_to(log_dir).as_posix(), text))
    for finding in scan_object_for_secrets(dict(record)):
        categories[finding.category] = categories.get(finding.category, 0) + 1
    for key in ("metrics_summary", "tags", "exp_slug", "node_id"):
        for finding in scan_object_for_secrets(projection.get(key)):
            categories[finding.category] = categories.get(finding.category, 0) + 1
    for path, text in payloads:
        for finding in find_secret_findings(text, path=path):
            categories[finding.category] = categories.get(finding.category, 0) + 1
    return {"files_scanned": scanned, "categories": categories, "hits": sum(categories.values())}


def _log_target(log_dir: Path) -> Path:
    runs = sorted(path for path in log_dir.glob("run-*") if path.is_dir())
    return runs[0] if runs else log_dir


def _swanlab_command(exp_root: Path, target: Path, cfg: Mapping[str, Any], options: Mapping[str, Any], *, project: str | None = None, workspace: str | None = None, host: str | None = None, swanlab_id: str | None = None) -> list[str]:
    configured = options.get("command") or cfg.get("swanlab_command")
    if isinstance(configured, str) and configured.strip():
        command = shlex.split(configured, posix=os.name != "nt")
        if command and Path(command[0]).name in {"python", "python3", "py"} and "-m" not in command:
            command.extend(["-m", "swanlab"])
    elif (Path(exp_root) / "pyproject.toml").is_file() and shutil.which("uv"):
        command = [shutil.which("uv") or "uv", "run", "--project", str(exp_root), "python", "-m", "swanlab"]
    else:
        command = [sys.executable, "-m", "swanlab"]
    command.extend(["sync", str(target)])
    for flag, value in (("-p", project), ("-w", workspace), ("--host", host), ("--id", swanlab_id)):
        if value:
            command.extend([flag, str(value)])
    return command


def sync_runs(
    exp_root: Path,
    *,
    run_ids: Sequence[str] | None = None,
    dry_run: bool = False,
    include_voided: bool = False,
    force: bool = False,
    project: str | None = None,
    workspace: str | None = None,
    host: str | None = None,
    swanlab_id: str | None = None,
    timeout_seconds: float = DEFAULT_SWANLAB_TIMEOUT,
    runner: Callable[[list[str], Mapping[str, str], Path, float], tuple[int, str, str]] | None = None,
    secret_provider: SecretProvider | None = None,
    config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """自动执行秘密/策略门禁并同步本地 SwanLab 日志，无人工审批步骤。"""
    exp_root = Path(exp_root)
    cfg = _config(exp_root, config)
    options = _swanlab_config_from(cfg)
    allow_kinds = options.get("allow_kinds", ["official", "quick", "smoke"])
    if not isinstance(allow_kinds, list):
        allow_kinds = ["official", "quick", "smoke"]
    allow_dirty = options.get("allow_dirty", True) is not False
    projections = run_ctx.project_runs(run_ctx.read_index_events(exp_root)["events"])
    known = set(projections)
    if (exp_root / "runs").is_dir():
        known.update(path.parent.name for path in (exp_root / "runs").glob("*/*/run_record.json"))
    selected = list(run_ids) if run_ids else sorted(known)
    candidates: list[dict[str, Any]] = []
    scan_summary: dict[str, Any] = {"files_scanned": 0, "secret_categories": {}, "secret_pattern_hits": 0}
    warnings: list[str] = []
    for run_id in selected:
        try:
            state = run_ctx.load_run_state(exp_root, run_id)
        except PreconditionError:
            warnings.append(f"运行 {run_id} 无法读取，跳过")
            continue
        projection, record = state["projection"], state["run_record"]
        status = projection.get("status") or record.get("status")
        if not force and projection.get("sync_status") == "synced":
            continue
        run_kind = state["run_kind"]
        output_dir = state["output_dir"]
        log_dir = output_dir / SWANLAB_DIRNAME
        legacy_dir = output_dir / LEGACY_OFFLINE_DIRNAME
        current_has_logs = log_dir.is_dir() and any(
            path.is_file() and path.name not in SIDE_CAR_FILENAMES
            for path in log_dir.rglob("*")
        )
        legacy_has_logs = legacy_dir.is_dir() and any(
            path.is_file() and path.name not in SIDE_CAR_FILENAMES
            for path in legacy_dir.rglob("*")
        )
        if not log_dir.is_dir() or (not current_has_logs and legacy_has_logs):
            log_dir = output_dir / LEGACY_OFFLINE_DIRNAME
        reasons: list[str] = []
        if (status == "voided" or state.get("void_marker")) and not include_voided:
            reasons.append("voided")
        if run_kind not in allow_kinds:
            reasons.append(f"run_kind:{run_kind}")
        if not allow_dirty and (projection.get("git_dirty") is True or record.get("git_dirty") is True or int(projection.get("git_untracked_count") or record.get("git_untracked_count") or 0) > 0):
            reasons.append("git_dirty_or_untracked")
        if not log_dir.is_dir():
            reasons.append("swanlab_dir_missing")
        else:
            has_logs = any(path.is_file() and path.name not in SIDE_CAR_FILENAMES for path in log_dir.rglob("*"))
            if not has_logs:
                reasons.append("swanlab_logs_empty")
        scan = _scan_swanlab_dir(log_dir, record, projection)
        scan_summary["files_scanned"] += scan["files_scanned"]
        scan_summary["secret_pattern_hits"] += scan["hits"]
        for category, count in scan["categories"].items():
            scan_summary["secret_categories"][category] = scan_summary["secret_categories"].get(category, 0) + count
        if scan["hits"]:
            reasons.append("secret_pattern_detected")
        recorded_id = swanlab_id or record.get("swanlab_run_id") or _read_json(log_dir / SWANLAB_CONFIG_FILENAME).get("swanlab_run_id")
        candidates.append({
            "run_id": run_id,
            "run_kind": run_kind,
            "status": status,
            "sync_status": projection.get("sync_status"),
            "log_dir": log_dir.relative_to(exp_root).as_posix(),
            "swanlab_run_id": recorded_id,
            "eligible": not reasons,
            "reasons": reasons,
            "warnings": [] if not (log_dir.is_dir() and not any(path.is_file() and path.name not in SIDE_CAR_FILENAMES for path in log_dir.rglob("*"))) else ["SwanLab 目录仅含元数据侧车文件"],
        })
    eligible = [item for item in candidates if item["eligible"]]
    result: dict[str, Any] = {
        "ok": dry_run or not candidates or len(eligible) == len(candidates),
        "dry_run": dry_run,
        "candidates": candidates,
        "eligible_count": len(eligible),
        "ineligible_count": len(candidates) - len(eligible),
        "warnings": warnings,
        "scan_summary": scan_summary,
        "receipts": [],
        "synced_count": 0,
        "failed_count": 0,
        "exit_code": 0,
    }
    if dry_run or not eligible:
        result["ok"] = dry_run or not candidates
        result["exit_code"] = 0 if result["ok"] else 1
        return result
    provider = secret_provider or SecretProvider()
    credentials = detect_swanlab_credentials(secret_provider=provider, environ=provider.environ, exp_root=exp_root)
    if not credentials["authenticated"]:
        raise PreconditionError("SwanLab 凭据不可用，无法同步", code="SECRET_UNAVAILABLE")
    api_key = provider.get("SWANLAB_API_KEY")
    child_env = dict(os.environ)
    if api_key:
        child_env["SWANLAB_API_KEY"] = api_key
    for item in eligible:
        run_id = item["run_id"]
        log_dir = exp_root / item["log_dir"]
        target = _log_target(log_dir)
        command = _swanlab_command(exp_root, target, cfg, options, project=project, workspace=workspace, host=host or options.get("api_host"), swanlab_id=item["swanlab_run_id"])
        started = _now()
        returncode, stdout, stderr = (runner or _default_runner)(command, child_env, exp_root, float(timeout_seconds))
        stdout = _scrub_verbatim_secret(stdout, api_key)
        stderr = _scrub_verbatim_secret(stderr, api_key)
        status = "synced" if returncode == 0 else _classify_failure(returncode, stderr, stdout)
        detected = _detect_swanlab_id(stdout, log_dir)
        if detected:
            _persist_swanlab_id(exp_root, run_id, detected)
        receipt = {
            "schema_version": 1,
            "receipt_id": f"rcpt-{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}",
            "run_id": run_id,
            "node_id": run_ctx.load_run_state(exp_root, run_id)["run_record"].get("node_id"),
            "mode": run_ctx.load_run_state(exp_root, run_id)["run_record"].get("swanlab_mode", "offline"),
            "status": status,
            "started_at_utc": _iso(started),
            "finished_at_utc": _iso(),
            "swanlab_run_id": detected or item["swanlab_run_id"],
            "remote_url": _extract_remote_url(stdout),
            "error_redacted": None if returncode == 0 else _redacted_error(stderr, stdout, f"exit={returncode}"),
        }
        _append_receipt(exp_root, receipt)
        _sync_event(exp_root, run_id, "sync_completed" if status == "synced" else "sync_failed", status, receipt_id=receipt["receipt_id"], swanlab_id=receipt["swanlab_run_id"], error=receipt["error_redacted"])
        result["receipts"].append(receipt)
        result["synced_count" if status == "synced" else "failed_count"] += 1
    result["ok"] = result["failed_count"] == 0 and result["ineligible_count"] == 0
    result["exit_code"] = 0 if result["ok"] else 1
    return result


def sync_status_summary(exp_root: Path, *, config: Mapping[str, Any] | None = None) -> dict[str, Any]:
    exp_root = Path(exp_root)
    cfg = _config(exp_root, config)
    options = _swanlab_config_from(cfg)
    projections = run_ctx.project_runs(run_ctx.read_index_events(exp_root)["events"])
    counts: dict[str, int] = {}
    for projection in projections.values():
        status = str(projection.get("sync_status") or "not_synced")
        counts[status] = counts.get(status, 0) + 1
    provider = SecretProvider()
    credentials = detect_swanlab_credentials(secret_provider=provider, environ=provider.environ, exp_root=exp_root)
    receipts = read_receipts(exp_root)
    return {
        "ok": True,
        "default_mode": options.get("mode") or DEFAULT_MODE,
        "status_counts": counts,
        "credentials": credentials,
        "total_receipts": len(receipts),
        "recent_receipts": receipts[-5:],
    }


def _version_tuple(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", value)[:3])


def doctor_swanlab(
    exp_root: Path | None = None,
    *,
    online: bool = False,
    host: str | None = None,
    secret_provider: SecretProvider | None = None,
    runner: Callable[[list[str], Mapping[str, str], Path, float], tuple[int, str, str]] | None = None,
) -> dict[str, Any]:
    """只读诊断凭据来源、SDK 能力与可选网络连通性。"""
    provider = secret_provider or SecretProvider()
    credentials = detect_swanlab_credentials(secret_provider=provider, environ=provider.environ, exp_root=exp_root)
    checks: list[dict[str, Any]] = []
    try:
        version = metadata.version("swanlab")
    except metadata.PackageNotFoundError:
        version = None
    parsed = _version_tuple(version or "")
    checks.extend([
        {"name": "sdk_available", "ok": version is not None, "version": version},
        {"name": "run_series", "ok": parsed >= (0, 9, 0), "required": ">=0.9.0"},
        {"name": "define_metric", "ok": parsed >= (0, 10, 0), "required": ">=0.10.0"},
        {"name": "run_histograms", "ok": parsed > (0, 10, 4), "required": ">0.10.4"},
    ])
    if online:
        command_env = dict(os.environ)
        key = provider.get("SWANLAB_API_KEY")
        if key:
            command_env["SWANLAB_API_KEY"] = key
        if host:
            command_env["SWANLAB_API_HOST"] = host
        for name in ("ping", "verify"):
            returncode, stdout, stderr = (runner or _default_runner)([sys.executable, "-m", "swanlab", name], command_env, Path(exp_root or Path.cwd()), 30.0)
            stdout = _scrub_verbatim_secret(stdout, key)
            stderr = _scrub_verbatim_secret(stderr, key)
            checks.append({"name": name, "ok": returncode == 0, "exit_code": returncode, "output": _redacted_error(stderr, stdout)})
    return {"ok": credentials["authenticated"] and all(item["ok"] for item in checks), "credentials": credentials, "sdk_version": version, "checks": checks}
