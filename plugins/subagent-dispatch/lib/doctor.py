"""Read-only configuration, UGW, carrier, and authentication diagnostics."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from lib.config import ConfigError, load_config
from lib.drivers import DependencyError, command_line, resolve_executable
from lib.profiles import ProfileError, resolve_models
from lib.redact import redact_text


class DoctorError(RuntimeError):
    def __init__(self, message: str, code: int = 5):
        super().__init__(message)
        self.code = code


_NODE_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")
_TIANSHU_NODE_REQUIREMENT = "Node.js ^24.22.1 || ^26.12.1"


def is_supported_tianshu_node(version_text: str) -> bool:
    """Match tianshu-harness engines.node (`^24.22.1 || ^26.12.1`)."""
    match = _NODE_VERSION_RE.match((version_text or "").strip())
    if not match:
        return False
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if major == 24:
        return (minor, patch) >= (22, 1)
    if major == 26:
        return (minor, patch) >= (12, 1)
    return False


def _resolve_tianshu_node(tianshu_binary: str | None) -> str | None:
    if tianshu_binary:
        sibling = Path(tianshu_binary).parent / ("node.exe" if os.name == "nt" else "node")
        if sibling.is_file():
            return str(sibling)
    return shutil.which("node")


def _check_tianshu_node(tianshu_binary: str | None) -> dict[str, Any]:
    node_bin = _resolve_tianshu_node(tianshu_binary)
    if not node_bin:
        return {
            "name": "runtime:tianshu-node",
            "ok": False,
            "path": None,
            "detail": f"未找到 Node.js；tianshu-harness 需要 {_TIANSHU_NODE_REQUIREMENT}",
        }
    try:
        result = subprocess.run(
            [node_bin, "-v"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            shell=False,
            check=False,
        )
        version = (result.stdout or result.stderr or "").strip().splitlines()[0] if (result.stdout or result.stderr or "").strip() else ""
        if result.returncode == 0 and is_supported_tianshu_node(version):
            return {"name": "runtime:tianshu-node", "ok": True, "path": node_bin, "version": version}
        detail = f"检测到 Node.js {version or '(未知版本)'}（{node_bin}），不满足 tianshu-harness 要求的 {_TIANSHU_NODE_REQUIREMENT}"
        return {"name": "runtime:tianshu-node", "ok": False, "path": node_bin, "version": version, "detail": detail}
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "name": "runtime:tianshu-node",
            "ok": False,
            "path": node_bin,
            "detail": f"Node.js 版本探测失败（{exc}）；tianshu-harness 需要 {_TIANSHU_NODE_REQUIREMENT}",
        }


def doctor() -> tuple[dict[str, Any], int]:
    try:
        cfg = load_config()
    except ConfigError as exc:
        raise DoctorError(str(exc), 2) from exc
    checks: list[dict[str, Any]] = []
    try:
        profiles = resolve_models(cfg)
    except ProfileError as exc:
        raise DoctorError(str(exc), 5) from exc
    checks.append({"name": "ugw-profiles", "ok": True})
    harness_set: set[str] = set()
    for model in cfg.models.values():
        harness_set.add(model["harness"])
        fallback = model.get("fallback_harness")
        if fallback:
            harness_set.add(fallback)
    harnesses = sorted(harness_set)
    for harness in harnesses:
        binary = shutil.which(harness)
        if binary is None and harness == "tianshu":
            binary = shutil.which("rivet")
        checks.append({"name": f"binary:{harness}", "ok": binary is not None, "path": binary})
        if harness == "tianshu":
            checks.append(_check_tianshu_node(binary))
    for model_id, model in cfg.models.items():
        command = model.get("auth_check") or []
        if command:
            try:
                result = subprocess.run(command_line(resolve_executable(command[0], *command[1:])), stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, shell=False, check=False)
                ok = result.returncode == 0
                detail = redact_text((result.stderr or result.stdout)[-500:], cfg.secrets)
            except (OSError, subprocess.SubprocessError, DependencyError) as exc:
                ok, detail = False, redact_text(str(exc), cfg.secrets)
            checks.append({"name": f"auth:{model_id}", "ok": ok, "detail": detail})
    ok = all(check["ok"] for check in checks)
    return {"ok": ok, "checks": checks, "models": profiles["models"], "warnings": [*cfg.warnings, *profiles["warnings"]]}, 0 if ok else 5
