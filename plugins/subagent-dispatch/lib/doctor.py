"""Read-only configuration, UGW, carrier, and authentication diagnostics."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any

from lib.config import ConfigError, load_config
from lib.drivers import DependencyError, command_line, resolve_executable
from lib.profiles import ProfileError, resolve_models
from lib.redact import redact_text


class DoctorError(RuntimeError):
    def __init__(self, message: str, code: int = 5):
        super().__init__(message)
        self.code = code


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
    harnesses = sorted({model["harness"] for model in cfg.models.values()})
    for harness in harnesses:
        binary = shutil.which(harness)
        checks.append({"name": f"binary:{harness}", "ok": binary is not None, "path": binary})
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
