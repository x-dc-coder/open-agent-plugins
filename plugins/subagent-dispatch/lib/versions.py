"""Guard-safe semantic versions and local carrier snapshots."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

_VERSION = re.compile(r"(?<!\d)(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?")
_PART = re.compile(r"^(>=|<=|>|<|\^|~|=)?\s*v?(\d+)(?:\.(\d+|x|\*))?(?:\.(\d+|x|\*))?$")


def parse_version(text: str) -> tuple[int, int, int, str, str] | None:
    match = _VERSION.search(str(text or ""))
    return (int(match[1]), int(match[2]), int(match[3]), match[4] or "", match[5] or "") if match else None


def _compare(version: tuple[int, int, int, str, str], target: tuple[int, int, int], op: str) -> bool:
    left, right = version[:3], target
    return {"^": left >= right, "~": left >= right, "=": left == right, ">=": left >= right,
            "<=": left <= right, ">": left > right, "<": left < right, "": left == right}[op]


def in_range(version: Any, spec: str) -> bool:
    if version is None or not isinstance(spec, str):
        return False
    for union in spec.split("||"):
        terms = union.strip().split()
        if not terms:
            continue
        matched = True
        for term in terms:
            match = _PART.match(term)
            if not match or version is None:
                matched = False
                break
            op = match[1] or ""
            major = int(match[2])
            minor_raw, patch_raw = match[3], match[4]
            upper = None
            if op == "^":
                if major > 0:
                    upper = (major + 1, 0, 0)
                elif int(minor_raw or 0) > 0:
                    upper = (0, int(minor_raw) + 1, 0)
                else:
                    upper = (0, 0, int(patch_raw or 0) + 1)
            elif op == "~":
                upper = (major + 1, 0, 0) if minor_raw in (None, "x", "*") else (major, int(minor_raw) + 1, 0)
            if minor_raw in (None, "x", "*"):
                target = (major, 0, 0)
                next_target = (major + 1, 0, 0)
            elif patch_raw in (None, "x", "*"):
                target = (major, int(minor_raw), 0)
                next_target = (major, int(minor_raw) + 1, 0)
            else:
                target = (major, int(minor_raw), int(patch_raw))
                next_target = (major, int(minor_raw) + 1, 0)
            op = ">=" if op in {"^", "~"} else ("=" if op == "" else op)
            if patch_raw in ("x", "*") or minor_raw in ("x", "*"):
                op = ">="
            if not _compare(version, target, op):
                matched = False
            if (upper is not None and op == ">=") or "x" in term or "*" in term:
                matched = matched and version[:3] < (upper or next_target)
        if matched:
            return True
    return False


def classify_drift(version_text: str, baseline: dict[str, Any], required_flags_present: list[str] | None) -> tuple[str, list[str]]:
    version = parse_version(version_text)
    if version is None:
        return "unknown", ["version_unparseable"]
    missing = [] if required_flags_present is None else sorted(set(baseline.get("required_flags", [])) - set(required_flags_present))
    if missing:
        return "incompatible", ["missing_flags:" + ",".join(missing)]
    if not in_range(version, str(baseline.get("tested_range", ""))):
        return "incompatible", ["outside_tested_range"]
    if required_flags_present is None:
        return "unverified", ["help_unavailable"]
    return "in_baseline", []


def state_directory() -> Path:
    root = os.environ.get("XDG_STATE_HOME")
    return (Path(root).expanduser() if root else Path.home() / ".local" / "state") / "agent-plugins" / "subagent-dispatch"


def snapshot_path() -> Path:
    return state_directory() / "harness-versions.json"


def read_snapshot(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    if source.stat().st_size > 1024 * 1024:
        raise ValueError("版本快照超过 1MiB")
    data = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("版本快照必须是对象")
    return data


def write_snapshot(path: str | Path, data: dict[str, Any]) -> None:
    from lib.fs import atomic_write_text
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def detect_snapshot_drift(snapshot: dict[str, Any], baselines: dict[str, Any]) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    carriers = snapshot.get("carriers", {})
    if not isinstance(carriers, dict):
        return findings
    for carrier, record in carriers.items():
        if not isinstance(record, dict):
            continue
        path_text = record.get("path")
        if not isinstance(path_text, str) or len(path_text) > 4096:
            continue
        try:
            stat = os.stat(path_text)
        except FileNotFoundError:
            findings.append({"carrier": carrier, "reason": "path_missing", "path": path_text})
            continue
        except OSError:
            # Permission and transient stat failures must not block a host session.
            continue
        if "size" in record and stat.st_size != record["size"]:
            findings.append({"carrier": carrier, "reason": "binary_changed", "path": path_text})
        elif "mtime_ns" in record and stat.st_mtime_ns != record["mtime_ns"]:
            reason = "path_mtime_changed" if os.name == "nt" and Path(path_text).suffix.lower() in {".cmd", ".bat", ".ps1"} else "binary_changed"
            findings.append({"carrier": carrier, "reason": reason, "path": path_text})
        baseline = baselines.get("carriers", {}).get(carrier, {}) if isinstance(baselines, dict) else {}
        version = parse_version(str(record.get("version") or ""))
        if version is not None and baseline.get("tested_range") and not in_range(version, str(baseline["tested_range"])):
            findings.append({"carrier": carrier, "reason": "outside_tested_range", "path": path_text})
        if record.get("drift_status") in {"incompatible", "unverified"}:
            findings.append({"carrier": carrier, "reason": str(record["drift_status"]), "path": path_text})
    return findings
