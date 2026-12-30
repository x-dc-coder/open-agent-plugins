"""Standard-library-only four-event Hook guard regression coverage."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def _run(helper, root, event, *, tool="", args=None):
    env = {"PYTHONPATH": str(helper), "PYTHONUTF8": "1",
           "HOME": str(root.parent / "home"), "USERPROFILE": str(root.parent / "home")}
    for name in ("SystemRoot", "WINDIR"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    return subprocess.run(
        [sys.executable, "-S", "-m", "exp_contract.hook_guard", "guard", "--event", event, "--json"],
        input=json.dumps({"schema_version": 1, "workspace_root": str(root),
                          "tool_name": tool, "tool_args": args or {}}),
        text=True, capture_output=True, env=env, timeout=20, check=False,
    )


@pytest.mark.parametrize("event", ["SessionStart", "PreToolUse", "PostToolUse", "Stop"])
def test_python_dash_S_all_four_events(tmp_path, helpers, event):
    root = tmp_path / "exp"
    root.mkdir()
    (root / ".exp-contract.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    proc = _run(helpers.LIB_DIR, root, event, tool="run_command",
                args={"command": "exp-contract sync push"})
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["status"] == "ok"
    assert payload["data"]["decision"] in {"allow", "continue"}


@pytest.mark.parametrize(("command", "expected_code"), [
    ("exp-contract sync push", ""),
    ("swanlab ping", ""),
    ("swanlab verify", ""),
    ("swanlab api run summary user/proj/r1", ""),
    ("swanlab api run metrics user/proj/r1 --keys loss --save outputs/official/r1/metrics.json", ""),
    ("swanlab sync ./swanlog", "USE_CONTRACT_SYNC"),
    ("swanlab api run metrics user/proj/r1 --keys loss --save", "SWANLAB_SAVE_UNTRACKED_GUARD"),
    ("swanlab api run metrics user/proj/r1 --keys loss --save root_dump.json", "SWANLAB_SAVE_UNTRACKED_GUARD"),
])
def test_swanlab_command_policy_codes(tmp_path, helpers, command, expected_code):
    root = tmp_path / "exp"
    root.mkdir()
    (root / ".exp-contract.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    proc = _run(helpers.LIB_DIR, root, "PreToolUse", tool="run_command", args={"command": command})
    assert proc.returncode == 0, proc.stderr
    decision = json.loads(proc.stdout)["data"]
    assert decision["code"] == expected_code
    assert decision["decision"] == ("deny" if expected_code else "allow")


def test_dash_S_protected_path_and_malformed_protocol(tmp_path, helpers):
    root = tmp_path / "exp"
    root.mkdir()
    (root / ".exp-contract.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    proc = _run(helpers.LIB_DIR, root, "PreToolUse", tool="write_file",
                args={"file_path": "sync/receipts.jsonl", "content": "{}"})
    assert proc.returncode == 0 and json.loads(proc.stdout)["data"]["code"] == "PROTECTED_PATH"
    env = {"PYTHONPATH": str(helpers.LIB_DIR), "PYTHONUTF8": "1"}
    bad = subprocess.run(
        [sys.executable, "-S", "-m", "exp_contract.hook_guard", "guard", "--event", "Stop", "--json"],
        input="not-json", text=True, capture_output=True, env=env, timeout=20, check=False,
    )
    assert bad.returncode == 2
    assert json.loads(bad.stdout)["error"]["code"] == "INVALID_HOOK_REQUEST"


@pytest.mark.parametrize("path", ["runs/official/run-1/gate_results.json", "runs/*/gate_results.json"])
def test_gate_results_are_protected(tmp_path, helpers, path):
    root = tmp_path / "exp"
    root.mkdir()
    (root / ".exp-contract.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    proc = _run(helpers.LIB_DIR, root, "PreToolUse", tool="write_file",
                args={"file_path": path, "content": "{}"})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["data"]["code"] == "PROTECTED_PATH"


def test_run_subdirectory_destructive_delete_and_overwrite_are_protected(tmp_path, helpers):
    root = tmp_path / "exp"
    run_dir = root / "runs" / "official" / "run-1"
    run_dir.mkdir(parents=True)
    (root / ".exp-contract.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    (run_dir / "gate_results.json").write_text("{}", encoding="utf-8")
    for cmd in ("rm -rf runs/official/run-1", "cp evil.json runs/official/run-1/"):
        proc = _run(helpers.LIB_DIR, root, "PreToolUse", tool="run_command", args={"command": cmd})
        assert proc.returncode == 0, proc.stderr
        assert json.loads(proc.stdout)["data"]["decision"] == "deny", cmd
