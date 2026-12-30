"""本次 Tier 1 安全收口与核心状态机缺陷的回归测试。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from exp_contract import cli
from exp_contract import env_profile as env_mod
from exp_contract import guards
from exp_contract import hook_guard
from exp_contract import run_ctx


def _request(root: Path, event: str = "PreToolUse", **kwargs):
    return {
        "schema_version": 1,
        "event": event,
        "workspace_root": str(root),
        "tool_name": kwargs.pop("tool_name", "write_file"),
        "tool_args": kwargs.pop("tool_args", {}),
        "file_path": kwargs.pop("file_path", ""),
        **kwargs,
    }


def _decision(request):
    result = hook_guard.evaluate_policy(request, environ={})
    assert result["status"] == "ok"
    return result["data"]


def _experiment(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".exp-contract.yaml").write_text("schema_version: 1\n", encoding="utf-8")
    return root


def test_plain_repository_allows_contract_like_names(tmp_path):
    root = tmp_path / "ordinary"
    root.mkdir()
    for event in hook_guard.EVENTS:
        sample = "=".join(("tok" + "en", "abcdefghijklmnop"))
        assert _decision(_request(root, event, tool_args={"content": sample}))["decision"] == "allow"
    assert _decision(_request(root, file_path="runs/index.jsonl", tool_args={"content": "{}"}))["decision"] == "allow"


def test_path_metadata_is_not_secret_scanned(tmp_path):
    root = _experiment(tmp_path / "exp")
    secret = "s" + "k-" + "a" * 24
    path = root / ("notes-" + secret + ".txt")
    assert _decision(_request(root, file_path=str(path), tool_args={"content": "safe"}))["decision"] == "allow"
    assert _decision(_request(root, file_path="notes.txt", tool_args={"content": secret}))["decision"] == "deny"


@pytest.mark.parametrize("target", [
    "canonical/CANONICAL.json",
    "canonical/snapshots/v1.json",
    "canonical/events.jsonl",
    "runs/index.jsonl",
    "runs/archive/index-000001.jsonl",
    "runs/official/run/run_record.json",
    "runs/official/run/RUN.voided-20261221T000000Z.json",
    "prereg/sft/v1/prereg.frozen.json",
    "sync/receipts.jsonl",
    "sync/sync_receipts.jsonl",
    "guards/guard_pins.jsonl",
])
def test_protected_contract_paths_are_denied(tmp_path, target):
    root = _experiment(tmp_path / "exp")
    result = _decision(_request(root, file_path=target, tool_args={"content": "{}"}))
    assert result["decision"] == "deny"
    assert "exp-contract" in result["message"]
    assert "run_ctx" not in result["message"]


def test_frozen_prereg_sibling_and_finalized_manifest_files_are_denied(tmp_path):
    root = _experiment(tmp_path / "exp")
    frozen_dir = root / "prereg" / "sft" / "v1"
    frozen_dir.mkdir(parents=True)
    (frozen_dir / "prereg.frozen.json").write_text("{}", encoding="utf-8")
    assert _decision(_request(root, file_path="prereg/sft/v1/prereg.json"))["decision"] == "deny"
    output = root / "outputs" / "official" / "run"
    output.mkdir(parents=True)
    artifact = output / "predictions.jsonl"
    artifact.write_text("{}\n", encoding="utf-8")
    (output / "manifest.json").write_text(json.dumps({"finalized": True, "files": [{"path": "predictions.jsonl"}]}), encoding="utf-8")
    for target in ("outputs/official/run/manifest.json", "outputs/official/run/predictions.jsonl"):
        result = _decision(_request(root, file_path=target))
        assert result["decision"] == "deny", (target, result, list((root / "outputs").glob("**/manifest.json")))


@pytest.mark.parametrize("command", [
    "cp draft.json runs/index.jsonl",
    "Remove-Item runs\\index*",
    "cd guards && Set-Content guard_pins.jsonl '{}'",
    "swanlab sync outputs/official/run/swanlab_offline",
    "swanlab api run metrics user/proj/r1 --keys loss --save",
    "swanlab api run metrics user/proj/r1 --keys loss --save root_dump.json",
])
def test_mutating_commands_and_forged_approval_are_denied(tmp_path, command):
    root = _experiment(tmp_path / "exp")
    result = _decision(_request(root, tool_name="run_command", tool_args={"command": command}))
    assert result["decision"] == "deny", (command, result)
    assert result["message"]


def test_out_of_workspace_sync_bypass_and_node_id_redaction(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    for cmd in (
        "swanlab --offline-dir /tmp/off sync",
        "python -m swanlab --offline-dir /tmp/off sync",
        "exp-contract --exp-root /tmp/exp \"sync\" approve syncplan-1",
    ):
        res = _decision(_request(plain, tool_name="run_command", tool_args={"command": cmd}))
        assert res["decision"] == "allow", (cmd, res)
    secret_val = "s" + "k-" + "b" * 24
    s_plain = hook_guard.evaluate_policy(_request(plain, "SessionStart"), environ={"EXP_NODE_ID": secret_val})["data"]
    assert "<redacted>" in s_plain["message"] and secret_val not in s_plain["message"]
    exp = _experiment(tmp_path / "exp")
    s_bad = hook_guard.evaluate_policy(_request(exp, "SessionStart"), environ={"EXP_NODE_ID": "Bad Node!"})["data"]
    assert "node_id=<invalid>" in s_bad["message"]
    s_ok = hook_guard.evaluate_policy(_request(exp, "SessionStart"), environ={"EXP_NODE_ID": "gpu03"})["data"]
    assert "node_id=gpu03" in s_ok["message"]


def test_apply_patch_extracts_all_targets(tmp_path):
    root = _experiment(tmp_path / "exp")
    patch = "*** Begin Patch\n*** Add File: notes.txt\n+ok\n*** Add File: sync/receipts.jsonl\n+{}\n*** End Patch"
    assert _decision(_request(root, tool_name="apply_patch", tool_args={"patch": patch}))["decision"] == "deny"


def test_post_tool_use_detects_drift_and_stop_reads_archive(tmp_path):
    root = _experiment(tmp_path / "exp")
    prereg_dir = root / "prereg" / "sft" / "v1"
    prereg_dir.mkdir(parents=True)
    prereg = {"schema_version": 1, "exp_slug": "sft"}
    (prereg_dir / "prereg.json").write_text(json.dumps(prereg), encoding="utf-8")
    frozen = {"prereg_sha256": "0" * 64}
    (prereg_dir / "prereg.frozen.json").write_text(json.dumps(frozen), encoding="utf-8")
    result = _decision(_request(root, "PostToolUse", file_path=str(prereg_dir / "prereg.frozen.json")))
    assert result["decision"] == "continue" and result["code"] == "POST_HASH_DRIFT"
    archive = root / "runs" / "archive"
    archive.mkdir(parents=True)
    (archive / "index-000001.jsonl").write_text(json.dumps({"run_id": "archived-run", "status": "running", "ts_utc": "2026-12-21T00:00:00Z"}) + "\n", encoding="utf-8")
    result = _decision(_request(root, "Stop", tool_name="", tool_args={}))
    assert result["decision"] == "continue" and "archived-run" in result["message"]


def test_hook_guard_protocol_and_standard_library_entry(tmp_path):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "lib")
    proc = subprocess.run(
        [sys.executable, "-S", "-m", "exp_contract.hook_guard", "guard", "--event", "SessionStart", "--json"],
        input=json.dumps({"schema_version": 1}), text=True, capture_output=True, env=env, check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["data"]["decision"] == "allow"
    exp = _experiment(tmp_path / "exp_stdlib")
    (exp / "runs" / "archive").mkdir(parents=True)
    (exp / "runs" / "archive" / "index-000001.jsonl").write_text(
        json.dumps({"run_id": "stdlib-run", "status": "running", "ts_utc": "2026-12-21T00:00:00Z"}) + "\n",
        encoding="utf-8",
    )
    pre_proc = subprocess.run(
        [sys.executable, "-S", "-m", "exp_contract.hook_guard", "guard", "--event", "PreToolUse", "--json"],
        input=json.dumps(_request(exp, "PreToolUse", file_path="sync/receipts.jsonl", tool_args={"content": "{}"})),
        text=True, capture_output=True, env=env, check=False,
    )
    assert pre_proc.returncode == 0 and json.loads(pre_proc.stdout)["data"]["decision"] == "deny"
    stop_proc = subprocess.run(
        [sys.executable, "-S", "-m", "exp_contract.hook_guard", "guard", "--event", "Stop", "--json"],
        input=json.dumps(_request(exp, "Stop", tool_name="", tool_args={})),
        text=True, capture_output=True, env=env, check=False,
    )
    assert stop_proc.returncode == 0 and "stdlib-run" in json.loads(stop_proc.stdout)["data"]["message"]
    proc = subprocess.run(
        [sys.executable, "-S", "-m", "exp_contract.hook_guard", "guard", "--event", "SessionStart", "--json"],
        input="not-json", text=True, capture_output=True, env=env, check=False,
    )
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["status"] == "error"


def test_cross_run_anchor_uses_baseline_metric_and_artifact_path(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    baseline = helpers.complete_run(env, frozen_path, monkeypatch, kind="smoke")
    created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="smoke")
    output = env.root / created["output_dir"]
    output.mkdir(parents=True, exist_ok=True)
    (output / "predictions.jsonl").write_bytes((baseline.output_dir / "predictions.jsonl").read_bytes())
    metrics = baseline.eval_result["metrics"]
    anchor = guards.AnchorSource.from_dict({
        "anchor_run_id": baseline.run_id, "metric": "accuracy", "exp_slug": "sft",
        "artifact_path": "predictions.jsonl", "artifact_sha256": guards.sha256_file(output / "predictions.jsonl"),
    })
    checks = guards.check_anchor_against_run(
        env.root, anchor, run_id=created["run_id"], exp_slug="sft", output_dir=output,
        artifact_hashes={"predictions.jsonl": guards.sha256_file(output / "predictions.jsonl")}, metric_values=metrics,
    )
    assert checks and all(item.passed for item in checks)
    assert not guards.anchor_applies(
        guards.AnchorSource.from_dict({"anchor_run_id": baseline.run_id, "exp_slug": "other"}), run_id=created["run_id"], exp_slug="sft"
    )


def test_cross_run_artifact_only_pin_is_skipped_but_metric_pin_checked(tmp_path):
    (tmp_path / "guards").mkdir()
    guards.append_guard_pin(tmp_path, {"anchor_run_id": "old", "artifact_sha256": "a" * 64})
    guards.append_guard_pin(tmp_path, {"anchor_run_id": "old", "metric": "accuracy", "expected": 0.5})
    checks, errors = guards.check_matching_guard_pins(
        tmp_path, run_id="new", exp_slug="sft", artifact_hashes={"predictions.jsonl": "b" * 64}, metric_values={"accuracy": 0.5}
    )
    assert len(checks) == 1 and checks[0]["passed"] and not errors
    assert guards.verify_guard_pins(tmp_path)["ok"] is True


def test_anchor_split_and_dedup_hashes_are_compared(tmp_path):
    split = tmp_path / "split.json"
    dedup = tmp_path / "dedup.json"
    split.write_text('{"strategy":"entity"}', encoding="utf-8")
    dedup.write_text('{"hits":0}', encoding="utf-8")
    prereg = {"split_manifest": "split.json", "dedup_report": {"path": "dedup.json"}}
    split_sha, dedup_sha = guards.prereg_binding_hashes(tmp_path, prereg)
    anchor = guards.AnchorSource.from_dict({
        "anchor_run_id": "run", "split_manifest_sha256": split_sha,
        "dedup_report_sha256": dedup_sha,
    })
    checks = guards.check_anchor_against_run(
        tmp_path, anchor, run_id="run", exp_slug="sft", output_dir=tmp_path,
        artifact_hashes={}, metric_values={},
        split_manifest_sha256=split_sha, dedup_report_sha256=dedup_sha,
    )
    assert len(checks) == 2 and all(item.passed for item in checks)


def test_official_runs_allow_sidecars_but_reject_business_untracked(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    first = helpers.complete_run(env, frozen_path, monkeypatch, kind="official")
    state = guards.collect_git_state(env.root, exp_root=env.root)
    assert state["git_dirty"] is False
    assert state["git_untracked_count"] == 0, state["untracked_files"]
    assert state["sidecar_untracked_count"] > 0
    second = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="official")
    record = json.loads((env.root / second["run_dir"] / "run_record.json").read_text(encoding="utf-8"))
    assert record["git_untracked_count"] == 0 and record["sidecar_untracked_count"] > 0
    (env.root / "business.py").write_text("dirty = True\n", encoding="utf-8")
    with pytest.raises(guards.PreconditionError) as exc:
        helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="official")
    assert exc.value.code == "GIT_TREE_DIRTY"


def test_finalized_manifest_is_not_rewritten_and_mismatch_is_reported(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="smoke")
    before = (completed.output_dir / "manifest.json").read_bytes()
    rows = [{"id": "row-0", "y_true": "pos", "y_pred": "neg", "loss": 0.25}, {"id": "row-1", "y_true": "pos", "y_pred": "neg", "loss": 0.25}]
    (completed.output_dir / "predictions.jsonl").write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    run_ctx.run_evaluation(env.root, completed.run_id)
    assert (completed.output_dir / "manifest.json").read_bytes() == before
    report = run_ctx.verify_run(env.root, completed.run_id, write_report=False, update_ledger=False)
    assert report["ok"] is False
    assert any("manifest.evaluation_sha256" in message for message in report["errors"])


def test_project_runs_preserves_append_order_and_merges_metrics():
    events = [
        {"event_id": "a", "run_id": "r", "ts_utc": "2026-12-21T00:00:00Z", "status": "running", "metrics_summary": {"accuracy": 0.5}},
        {"event_id": "b", "run_id": "r", "ts_utc": "2026-12-21T00:00:00Z", "status": "succeeded", "metrics_summary": {"loss": 0.2}},
    ]
    state = run_ctx.project_runs(events)["r"]
    assert state["status"] == "succeeded"
    assert state["metrics_summary"] == {"accuracy": 0.5, "loss": 0.2}


def test_env_diff_nodes_and_unexpanded_root(tmp_path, helpers):
    root = tmp_path / "exp"
    _experiment(root)
    env_mod.write_env_profile(root, {"node_id": "node-a", "captured_at_utc": "2026-12-21T00:00:00Z", "hardware": {"gpu": "a"}, "dependencies": {"torch": "1"}, "public": {"A": "1"}, "secret_presence": {"KEY": True}})
    env_mod.write_env_profile(root, {"node_id": "node-b", "captured_at_utc": "2026-12-21T00:00:00Z", "hardware": {"gpu": "b"}, "dependencies": {"torch": "1"}, "public": {"A": "1"}, "secret_presence": {"KEY": False}})
    diff = env_mod.diff_env_profiles(root, node_a="node-a", node_b="node-b")
    assert diff["ok"] is False and diff["differences"]["hardware"]["gpu"] == {"a": "a", "b": "b"}
    nodes = env_mod.inspect_nodes(root)
    assert nodes["unregistered_nodes"] == ["node-a", "node-b"]
    assert run_ctx.resolve_exp_root(None, environ={"EXP_CONTRACT_ROOT": "${EXP_CONTRACT_ROOT}"}, cwd=root) == root.resolve()


def test_windows_acl_rejects_explicit_everyone_but_allows_missing_tool(tmp_path, monkeypatch):
    path = tmp_path / "secrets.env"
    path.write_text("X=value\n", encoding="utf-8")
    monkeypatch.setattr(env_mod.os, "name", "nt")
    monkeypatch.setattr(env_mod, "_run_icacls", lambda p: f"{p}\nEveryone:(F)\n")
    assert env_mod.check_secrets_file_permissions(path)[0] is False
    monkeypatch.setattr(env_mod, "_run_icacls", lambda p: None)
    assert env_mod.check_secrets_file_permissions(path)[0] is True


def test_mcp_self_check_has_seven_read_only_tools():
    from exp_contract import mcp_server

    report = mcp_server.self_check()
    assert report["ok"] and report["read_only"] and report["write_tools"] == 0
    assert report["all_tools_read_only"] and len(report["tools"]) == 7
    assert cli.main(["mcp", "self-check"]) == 0


def test_new_mcp_tools_are_read_only(helpers, tmp_path, monkeypatch):
    from exp_contract import mcp_server

    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="smoke")
    profile = {
        "node_id": "gpu03", "captured_at_utc": "2026-12-21T00:00:00Z",
        "hardware": {"gpu_model": "test-gpu"}, "dependencies": {}, "public": {},
        "secret_presence": {"SWANLAB_API_KEY": True},
    }
    _, profile_sha = env_mod.write_env_profile(env.root, profile)
    before = {path.relative_to(env.root).as_posix(): path.read_bytes() for path in env.root.glob("**/*") if path.is_file()}
    common = {"environ": {}, "cwd": env.root}
    profile_result = mcp_server.tool_ledger_get_env_profile(
        {"node_id": "gpu03", "captured_at_utc": "2026-12-21T00:00:00Z"}, **common
    )
    assert profile_result["env_profile_sha256"] == profile_sha
    assert profile_result["profile"]["secret_presence"] == {"SWANLAB_API_KEY": True}
    verified = mcp_server.tool_ledger_verify_report({"run_id": completed.run_id}, **common)
    assert verified["run_id"] == completed.run_id
    assert not (completed.run_dir / "verify_report.json").exists()
    after = {path.relative_to(env.root).as_posix(): path.read_bytes() for path in env.root.glob("**/*") if path.is_file()}
    assert after == before


def test_sync_empty_logs_warning(helpers, tmp_path, monkeypatch):
    from exp_contract import swanlab_gate

    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    helpers.complete_run(env, frozen_path, monkeypatch, kind="official")
    result = swanlab_gate.sync_runs(
        env.root, dry_run=True,
        secret_provider=env_mod.SecretProvider(use_keyring=False, environ={}),
    )
    assert result["eligible_count"] == 0
    assert result["candidates"][0]["reasons"] == ["swanlab_logs_empty"]
    assert result["candidates"][0]["warnings"]


def test_env_cli_commands_parse_and_execute(helpers, tmp_path, capsys):
    root = tmp_path / "exp"
    _experiment(root)
    env_mod.write_env_profile(root, {"node_id": "node-a", "captured_at_utc": "2026-12-21T00:00:00Z", "hardware": {}, "dependencies": {}, "public": {}, "secret_presence": {}})
    (root / "env" / "nodes.yaml").write_text("nodes:\n  - node_id: node-a\n", encoding="utf-8")
    assert cli.main(["--exp-root", str(root), "env", "nodes"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert cli.main(["--exp-root", str(root), "env", "diff", "--node-a", "node-a"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True
    env_mod.write_env_profile(
        root,
        {
            "node_id": "node-a",
            "captured_at_utc": "2026-12-21T01:00:00Z",
            "hardware": {},
            "dependencies": {},
            "public": {},
            "fingerprints": {"host_alias": "deadbeef"},
            "secret_presence": {},
        },
    )
    self_diff = env_mod.diff_env_profiles(root, node_a="node-a")
    assert self_diff["ok"] is False
    assert self_diff["differences"]["fingerprints"]["host_alias"] == {"a": None, "b": "deadbeef"}


def test_cross_run_anchor_fails_closed_when_baseline_or_metric_missing(tmp_path):
    assert guards.guard(None, None).passed is False
    missing_anchor = guards.AnchorSource.from_dict({"anchor_run_id": "20261215T093012Z-gpu03-sft-" + "0" * 32, "metric": "accuracy"})
    res = guards.check_anchor_against_run(
        tmp_path, missing_anchor, run_id="20261215T093013Z-gpu03-sft-" + "1" * 32,
        exp_slug="sft", output_dir=tmp_path, artifact_hashes={}, metric_values={},
    )
    assert res and res[0].passed is False and "baseline_unavailable" in res[0].reason


def test_manifest_finalize_idempotent_and_rejects_post_seal_mutation(tmp_path, helpers, monkeypatch, capsys):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="smoke")
    manifest_file = completed.output_dir / "manifest.json"
    before_bytes = manifest_file.read_bytes()
    assert cli.main(["--exp-root", str(env.root), "manifest", "finalize", "--run-id", completed.run_id]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["idempotent"] is True
    assert manifest_file.read_bytes() == before_bytes
    (completed.output_dir / "predictions.jsonl").write_text('{"id":"row-0","y_true":"pos","y_pred":"neg","loss":0.5}\n{"id":"row-1","y_true":"pos","y_pred":"pos","loss":0.5}\n', encoding="utf-8")
    assert cli.main(["--exp-root", str(env.root), "manifest", "finalize", "--run-id", completed.run_id]) == 2
    err_payload = json.loads(capsys.readouterr().out)
    assert err_payload["error"]["code"] == "MANIFEST_IMMUTABLE"
    assert manifest_file.read_bytes() == before_bytes


def test_finalize_before_eval_sequence_is_compatible_with_verify(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind="smoke")
    run_id = created["run_id"]
    out_dir = env.root / created["output_dir"]
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = [
        {"id": "row-0", "y_true": "pos", "y_pred": "pos", "loss": 0.2},
        {"id": "row-1", "y_true": "pos", "y_pred": "neg", "loss": 0.3},
    ]
    (out_dir / "predictions.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    assert cli.main(["--exp-root", str(env.root), "manifest", "finalize", "--run-id", run_id]) == 0
    sealed_bytes = (out_dir / "manifest.json").read_bytes()
    run_ctx.run_evaluation(env.root, run_id)
    assert (out_dir / "manifest.json").read_bytes() == sealed_bytes
    run_ctx.finish_run(env.root, run_id, status="succeeded")
    verified = run_ctx.verify_run(env.root, run_id)
    assert verified["ok"] is True, verified["errors"]


def test_sync_push_revalidates_void_and_secrets(tmp_path, helpers, monkeypatch):
    from exp_contract import swanlab_gate

    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="official")
    offline_dir = completed.output_dir / "swanlab_offline"
    offline_dir.mkdir(parents=True, exist_ok=True)
    (offline_dir / "run.log").write_text("metric=0.5\n", encoding="utf-8")
    (offline_dir / "run.log").write_text("s" + "k-" + "a" * 24, encoding="utf-8")
    called = []

    result = swanlab_gate.sync_runs(
        env.root,
        runner=lambda cmd, e, cwd, t: (called.append(cmd) or 0, "", ""),
        secret_provider=env_mod.SecretProvider(
            use_keyring=False, environ={"SWANLAB_API_KEY": "dummy-key"}),
    )
    assert result["ok"] is False and not called
    assert result["candidates"][0]["reasons"] == ["secret_pattern_detected"]


def test_narrowed_sidecar_rejects_unstructured_files_and_cross_node_stale_lock(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    (env.root / "outputs").mkdir(exist_ok=True)
    (env.root / "outputs" / "rogue_dataset.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    state = guards.collect_git_state(env.root, exp_root=env.root)
    assert state["git_untracked_count"] == 1
    lock_path = tmp_path / "guards" / ".pins.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(
        json.dumps({"pid": 999999, "node_id": "remote-node", "acquired_at_utc": "2000-01-01T00:00:00Z", "purpose": "pin"}),
        encoding="utf-8",
    )
    with pytest.raises(guards.PreconditionError) as exc:
        with run_ctx.file_lock(lock_path, node_id="local-node", stale_after=0.01, timeout=0.08, poll_interval=0.02):
            pass
    assert exc.value.code == "LOCK_TIMEOUT"


def test_windows_acl_rejects_inherited_everyone_in_temp_and_explicit_users(tmp_path, monkeypatch):
    temp_sub = tmp_path / "temp"
    temp_sub.mkdir(exist_ok=True)
    secret_path = temp_sub / "secrets.env"
    secret_path.write_text("K=V\n", encoding="utf-8")
    monkeypatch.setattr(env_mod.os, "name", "nt")
    monkeypatch.setattr(env_mod, "_run_icacls", lambda p: f"{p} Everyone:(I)(R)\n")
    assert env_mod.check_secrets_file_permissions(secret_path)[0] is False
    monkeypatch.setattr(env_mod, "_run_icacls", lambda p: f"{p} BUILTIN\\Users:(R)\n")
    assert env_mod.check_secrets_file_permissions(secret_path)[0] is False
    monkeypatch.setattr(env_mod, "_run_icacls", lambda p: f"{p} BUILTIN\\Users:(I)(RX)\n")
    assert env_mod.check_secrets_file_permissions(secret_path)[0] is True
