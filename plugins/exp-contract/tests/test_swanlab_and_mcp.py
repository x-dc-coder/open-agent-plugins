"""Read-only MCP transport and cross-plugin secret-policy contracts."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from exp_contract import mcp_server
from exp_contract import run_ctx as run_ctx_mod
from exp_contract import swanlab_gate as gate
from exp_contract.guards import find_secret_findings


def _minimal_subprocess_env(lib_dir, exp_root, isolated_home):
    env = {"PYTHONPATH": str(lib_dir), "EXP_CONTRACT_ROOT": str(exp_root),
           "PYTHONUTF8": "1", "HOME": str(isolated_home), "USERPROFILE": str(isolated_home)}
    for name in ("SystemRoot", "WINDIR"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    return env


def _mcp_requests(fixture):
    return [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "ledger_get_sync_status", "arguments": {"sync_status": "synced", "limit": 1}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
         "params": {"name": "ledger_list_runs", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
         "params": {"name": "ledger_write_something", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 6, "method": "ping"},
    ]


def _run_mcp(helpers, tmp_path, fixture):
    proc = subprocess.run(
        [sys.executable, "-m", "exp_contract.mcp_server"],
        input="\n".join(json.dumps(item) for item in _mcp_requests(fixture)) + "\n",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
        env=_minimal_subprocess_env(helpers.LIB_DIR, fixture.root, tmp_path / "home"),
        cwd=str(helpers.PLUGIN_ROOT), timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    return {item["id"]: item for item in responses}


def _payload(session, response_id):
    result = session[response_id]["result"]
    assert result["isError"] is False
    return json.loads(result["content"][0]["text"])


@pytest.fixture
def mcp_session(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="official")
    log = completed.output_dir / "swanlab" / "run.log"
    log.write_text("loss=0.5\n", encoding="utf-8")
    monkeypatch.setenv("SWANLAB_API_KEY", "mcp-runtime-test-key")
    gate.sync_runs(env.root, runner=lambda command, child_env, cwd, timeout: (
        0, "https://user:pass@example.invalid/runs/mcp-run?" + "=".join(("tok" + "en", "hidden")) + "#frag", ""))
    root_before = {p.relative_to(env.root).as_posix(): p.read_bytes() for p in env.root.glob("**/*") if p.is_file()}
    fixture = SimpleNamespace(root=env.root, run_id=completed.run_id)
    session = _run_mcp(helpers, tmp_path, fixture)
    root_after = {p.relative_to(env.root).as_posix(): p.read_bytes() for p in env.root.glob("**/*") if p.is_file()}
    assert root_after == root_before
    return SimpleNamespace(fixture=fixture, session=session)


def test_mcp_config_declaration_is_stdio_and_secret_free(helpers):
    text = (helpers.PLUGIN_ROOT / "mcp_config.json").read_text(encoding="utf-8")
    config = json.loads(text)
    assert list(config) == ["mcpServers"]
    server = config["mcpServers"]["exp-contract-ledger"]
    assert server["command"] == "uv" and server["args"][-2:] == ["-m", "exp_contract.mcp_server"]
    assert server["env"] == {"EXP_CONTRACT_ROOT": "${EXP_CONTRACT_ROOT}"}
    assert "sse" not in text.lower() and "serverurl" not in text.lower()
    assert find_secret_findings(text, path="mcp_config.json") == []


def test_mcp_jsonrpc_and_tools_are_read_only(mcp_session):
    session = mcp_session.session
    assert len(session) == 6
    assert session[1]["result"]["serverInfo"]["name"] == "exp-contract-ledger"
    assert session[6]["result"] == {}
    tools = session[2]["result"]["tools"]
    assert {tool["name"] for tool in tools} == {
        "ledger_list_runs", "ledger_get_run", "ledger_get_canonical",
        "ledger_get_sync_status", "ledger_diff_canonical", "ledger_get_env_profile",
        "ledger_verify_report",
    }
    assert all(tool["annotations"]["readOnlyHint"] is True for tool in tools)


def test_mcp_sync_status_counts_filters_and_sanitizes_receipts(mcp_session):
    payload = _payload(mcp_session.session, 3)["data"]
    assert payload["status_counts"] == {"synced": 1}
    assert payload["total"] == 1 and payload["items"][0]["run_id"] == mcp_session.fixture.run_id
    receipt = payload["recent_receipts"][0]
    assert receipt["remote_url"] == "https://example.invalid/runs/mcp-run"
    assert "hidden" not in json.dumps(payload) and "user:pass" not in json.dumps(payload)


def test_mcp_list_runs_and_unknown_write_tool(mcp_session):
    listed = _payload(mcp_session.session, 4)
    assert listed["data"]["items"][0]["status"] == "succeeded"
    error = mcp_session.session[5]["result"]
    assert error["isError"] is True
    assert json.loads(error["content"][0]["text"])["error"]["code"] == "TOOL_NOT_FOUND"


def test_mcp_sync_status_does_not_read_secrets(mcp_session, monkeypatch):
    from exp_contract import env_profile

    def forbidden(*args, **kwargs):
        pytest.fail("MCP read tool attempted to resolve credentials")

    monkeypatch.setattr(env_profile, "SecretProvider", forbidden)
    result = mcp_server.tool_ledger_get_sync_status(
        {"sync_status": "synced"}, environ={}, cwd=mcp_session.fixture.root,
    )
    assert result["status_counts"] == {"synced": 1}


def test_mcp_self_check_has_no_write_tools(helpers, tmp_path):
    report = mcp_server.self_check()
    assert report["ok"] and report["read_only"] is True
    assert report["write_tools"] == 0 and report["all_tools_read_only"] is True
    proc = subprocess.run(
        [sys.executable, "-m", "exp_contract.mcp_server", "--self-check"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        env=_minimal_subprocess_env(helpers.LIB_DIR, tmp_path / "missing", tmp_path / "home"),
        cwd=str(helpers.PLUGIN_ROOT), timeout=30, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == report


@pytest.mark.parametrize(
    ("sample", "expected_action"),
    [
        ("-----BEGIN " + "RSA PRIVATE KEY-----", "deny"),
        ("AK" + "IA" + "1234567890123456", "deny"),
        ("gh" + "p_" + "a" * 20, "deny"),
        ("github_" + "pat_" + "a" * 20, "deny"),
        ("s" + "k-" + "a" * 20, "deny"),
        ("xo" + "xb-" + "a" * 12, "deny"),
        ("Bea" + "rer " + "a" * 20, "deny"),
        ("=".join(("api" + "_key", '"abcdefghijklmnop"')), "deny"),
        ("=".join(("pass" + "word", "'abcdefghijkl'")), "deny"),
        ("=".join(("tok" + "en", "abcdefghijklmnop")), "deny"),
        ('api_key="${EXP_CONTRACT_SECRET}"', "allow"),
        ("=".join(("pass" + "word", '"changeme123"')), "allow"),
        ("ordinary experiment notes", "allow"),
    ],
)
def test_plugin_runtime_secret_policy(helpers, tmp_path, sample, expected_action):
    request = {"event": "PreToolUse", "tool_name": "write_file", "file_path": "notes.txt",
               "tool_args": {"content": sample}, "workspace_root": str(tmp_path)}
    (tmp_path / ".exp-contract.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    from exp_contract.hook_guard import evaluate_policy
    plugin_decision = evaluate_policy({**request, "schema_version": 1})
    assert plugin_decision["data"]["decision"] == expected_action
    assert sample not in str(plugin_decision)
