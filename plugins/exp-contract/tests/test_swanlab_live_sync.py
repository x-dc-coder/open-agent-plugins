"""Hermetic v0.2.0 live SwanLab, credential, and automatic-sync contracts."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from exp_contract import canonical as canonical_mod
from exp_contract import cli
from exp_contract import env_profile as env_mod
from exp_contract import run_ctx as run_ctx_mod
from exp_contract import swanlab_gate as gate
from exp_contract.guards import PreconditionError


def _provider(tmp_path, value="runtime-test-key"):
    secret_file = tmp_path / "secrets.env"
    secret_file.write_text("SWANLAB_API_KEY=" + value + "\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(secret_file, 0o600)
    return env_mod.SecretProvider(
        use_keyring=False,
        environ={"EXP_CONTRACT_SECRETS_FILE": str(secret_file)},
    )


@pytest.fixture
def live_run(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    monkeypatch.setattr(run_ctx_mod, "verify_signed_tag", helpers.fake_signed_tag_verify)
    created = run_ctx_mod.create_run(
        env.root, frozen_path, kind="official", node_id="gpu03",
        tags=["baseline"], secret_provider=_provider(tmp_path),
    )
    return SimpleNamespace(env=env, frozen_path=frozen_path, created=created,
                           run_id=created["run_id"], provider=_provider(tmp_path))


def _write_log(run, name="run.log", text="loss=0.5\n"):
    path = run.env.root / run.created["output_dir"] / "swanlab" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_default_online_ready_and_fallback_are_non_failing(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    monkeypatch.setattr(run_ctx_mod, "verify_signed_tag", helpers.fake_signed_tag_verify)
    online = run_ctx_mod.create_run(
        env.root, frozen_path, kind="official", node_id="gpu03",
        secret_provider=_provider(tmp_path),
    )
    assert gate.default_mode() == "online"
    assert online["swanlab"]["swanlab_mode"] == "online"
    assert online["swanlab"]["swanlab_fallback_reason"] is None
    config_dir = env.root / online["output_dir"] / "swanlab"
    assert (config_dir / "swanlab_config.json").is_file()
    assert (config_dir / "contract_init_config.json").is_file()
    assert online["run_record"]["sync_status"] == "online_ready"

    fallback = run_ctx_mod.create_run(
        env.root, frozen_path, kind="official", node_id="gpu03",
        secret_provider=env_mod.SecretProvider(
            use_keyring=False, environ={"EXP_CONTRACT_SECRETS_FILE": str(tmp_path / "missing")}
        ),
    )
    assert fallback["swanlab"]["swanlab_mode"] == "offline"
    assert fallback["swanlab"]["swanlab_fallback_reason"] == "credentials_unavailable"
    assert fallback["run_record"]["sync_status"] == "not_synced"


def test_build_swanlab_env_falls_back_when_credentials_disappear_after_run_creation(
    live_run, tmp_path, monkeypatch,
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "secrets.env").unlink()

    built = gate.build_swanlab_env(
        live_run.env.root, live_run.run_id, secret_provider=live_run.provider,
    )

    assert built["effective_mode"] == "offline"
    assert built["fallback_reason"] == "credentials_unavailable"
    assert built["env"]["SWANLAB_MODE"] == "offline"

    config_path = live_run.env.root / ".exp-contract.yaml"
    config_path.write_text(
        "schema_version: 1\nproject: paper-x\nswanlab:\n"
        "  mode: online\n  fallback_to_offline: false\n",
        encoding="utf-8",
    )
    with pytest.raises(PreconditionError) as exc:
        gate.build_swanlab_env(
            live_run.env.root, live_run.run_id, secret_provider=live_run.provider,
        )
    assert exc.value.code == "SECRET_UNAVAILABLE"


def test_strict_online_without_credentials_raises_exit_two(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    (env.root / ".exp-contract.yaml").write_text(
        "schema_version: 1\nproject: paper-x\nswanlab:\n  mode: online\n  fallback_to_offline: false\n",
        encoding="utf-8",
    )
    helpers.git_commit(env.root, "strict online config")
    monkeypatch.setattr(run_ctx_mod, "verify_signed_tag", helpers.fake_signed_tag_verify)
    with pytest.raises(PreconditionError) as exc:
        run_ctx_mod.create_run(env.root, frozen_path, kind="official", node_id="gpu03")
    assert exc.value.code == "SECRET_UNAVAILABLE" and exc.value.exit_code == 2


def test_swanlab_login_under_isolated_home_authenticates(tmp_path, monkeypatch):
    login = tmp_path / ".swanlab" / "token"
    login.parent.mkdir()
    login.write_text("test-login", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    provider = env_mod.SecretProvider(use_keyring=False, environ=os.environ)
    detected = env_mod.detect_swanlab_credentials(secret_provider=provider, environ=os.environ)
    assert detected["authenticated"] is True
    assert detected["source"] == "swanlab_login"


def test_secret_provider_priority_and_host_propagation(tmp_path, monkeypatch):
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text("SWANLAB_API_KEY=file-test-value\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(secrets_file, 0o600)
    provider = env_mod.SecretProvider(
        environ={"EXP_CONTRACT_SECRETS_FILE": str(secrets_file), "SWANLAB_API_KEY": "env-test-value"},
        use_keyring=True,
    )
    monkeypatch.setattr(provider, "_from_keyring", lambda name: "keyring-test-value")
    assert provider.get("SWANLAB_API_KEY") == "keyring-test-value"
    assert provider.source_of("SWANLAB_API_KEY") == "keyring"
    monkeypatch.setattr(provider, "_from_keyring", lambda name: None)
    assert provider.get("SWANLAB_API_KEY") == "file-test-value"
    secrets_file.unlink()
    file_only = env_mod.SecretProvider(
        environ={"EXP_CONTRACT_SECRETS_FILE": str(secrets_file), "SWANLAB_API_KEY": "env-test-value"},
        use_keyring=False,
    )
    assert file_only.get("SWANLAB_API_KEY") == "env-test-value"


def test_build_env_and_cli_formats_never_expose_secret(live_run, capsys):
    built = gate.build_swanlab_env(
        live_run.env.root, live_run.run_id, include_secrets=False,
        secret_provider=live_run.provider,
    )
    env = built["env"]
    assert built["effective_mode"] == "online"
    assert "SWANLAB_API_KEY" not in env
    assert env["SWANLAB_MODE"] == "online"
    assert env["SWANLAB_PROJECT_NAME"] == "paper-x"
    assert env["EXP_CONTRACT_RUN_ID"] == live_run.run_id
    assert Path(env["SWANLAB_LOG_DIR"]).is_dir()
    assert Path(env["EXP_CONTRACT_SWANLAB_CONFIG"]).is_file()
    tags = env["SWANLAB_EXPERIMENT_TAGS"].split(",")
    assert {"kind:official", "node:gpu03", "prereg:v1"} <= set(tags)
    for output_format in ("json", "pwsh", "sh"):
        assert cli.main(["--exp-root", str(live_run.env.root), "swanlab-env",
                         "--run-id", live_run.run_id, "--format", output_format]) == 0
        output = capsys.readouterr().out
        assert live_run.provider.get("SWANLAB_API_KEY") not in output
        assert "SWANLAB_API_KEY" not in output
        if output_format == "json":
            assert json.loads(output)["SWANLAB_MODE"] == "offline"


def test_exec_injects_secret_records_id_url_receipt_and_projection(live_run):
    calls = []

    def runner(command, child_env, cwd, timeout):
        calls.append((command, dict(child_env), cwd))
        return 0, "https://user:pass@example.invalid/runs/run-remote?" + "=".join(("tok" + "en", "hidden")) + "#frag\n", ""

    result = gate.exec_with_swanlab(
        live_run.env.root, live_run.run_id, ["--", "train"], runner=runner,
        secret_provider=live_run.provider,
    )
    assert result["ok"] and result["swanlab_run_id"] == "run-remote"
    assert result["remote_url"] == "https://example.invalid/runs/run-remote"
    assert calls[0][1]["SWANLAB_API_KEY"] == live_run.provider.get("SWANLAB_API_KEY")
    record = json.loads((live_run.env.root / live_run.created["run_dir"] / "run_record.json").read_text())
    config = json.loads((live_run.env.root / live_run.created["output_dir"] / "swanlab" / "swanlab_config.json").read_text())
    assert record["swanlab_run_id"] == config["swanlab_run_id"] == "run-remote"
    receipt = gate.read_receipts(live_run.env.root)[0]
    assert receipt["mode"] == "online" and receipt["status"] == "synced"
    assert "user:pass" not in receipt["remote_url"] and "token=" not in receipt["remote_url"]
    assert run_ctx_mod.load_run_state(live_run.env.root, live_run.run_id)["projection"]["sync_status"] == "synced"


def test_exec_and_sync_scrub_verbatim_injected_key_from_child_output(live_run):
    secret = "test_bare_injected_value"
    _write_log(live_run)

    def runner(command, child_env, cwd, timeout):
        assert child_env["SWANLAB_API_KEY"] == secret
        return 1, f"https://example.invalid/{secret}\n{secret}\n", f"child error: {secret}"

    provider = env_mod.SecretProvider(
        use_keyring=False, environ={"SWANLAB_API_KEY": secret},
    )
    executed = gate.exec_with_swanlab(
        live_run.env.root, live_run.run_id, ["train"], runner=runner,
        secret_provider=provider,
    )
    synced = gate.sync_runs(
        live_run.env.root, force=True, runner=runner, secret_provider=provider,
    )
    receipts = gate.read_receipts(live_run.env.root)
    events = run_ctx_mod.read_index_events(live_run.env.root)["events"]
    serialized = json.dumps({"exec": executed, "sync": synced, "receipts": receipts, "events": events})

    assert secret not in serialized
    assert "<REDACTED>" in executed["stdout"]
    assert "<REDACTED>" in executed["stderr"]
    assert "<REDACTED>" in executed["receipt"]["error_redacted"]
    assert secret not in executed["remote_url"]
    assert secret not in synced["receipts"][0]["remote_url"]
    assert "<REDACTED>" in synced["receipts"][0]["error_redacted"]


def test_resume_env_and_exec_force_recorded_swanlab_id(live_run, monkeypatch):
    live_run.created["run_record"]["swanlab_run_id"] = "recorded-id"
    record_path = live_run.env.root / live_run.created["run_dir"] / "run_record.json"
    record_path.write_text(json.dumps(live_run.created["run_record"]), encoding="utf-8")
    rows_path = run_ctx_mod.default_resume_rows_path(live_run.env.root, live_run.run_id)
    run_ctx_mod.append_rows(rows_path, [{"id": "row-1"}])
    run_ctx_mod.record_checkpoint(live_run.env.root, live_run.run_id, stage="train", segment_key="shard")
    monkeypatch.setenv("SWANLAB_API_KEY", "resume-test-key")
    resumed = run_ctx_mod.prepare_resume(live_run.env.root, live_run.run_id, stage="train", segment_key="shard")
    assert resumed["swanlab_env"]["SWANLAB_RUN_ID"] == "recorded-id"
    assert resumed["swanlab_env"]["SWANLAB_RUN_RESUME"] == "must"
    seen = {}

    def runner(command, child_env, cwd, timeout):
        seen.update(child_env)
        return 0, "", ""

    gate.exec_with_swanlab(live_run.env.root, live_run.run_id, ["train"], resume=True,
                           runner=runner, secret_provider=live_run.provider)
    assert seen["SWANLAB_RUN_ID"] == "recorded-id"
    assert seen["SWANLAB_RUN_RESUME"] == "must"


def test_removed_manual_sync_subcommands_exit_two(capsys):
    for subcommand in ("approve", "prepare", "execute"):
        assert cli.main(["sync", subcommand]) == 2
    capsys.readouterr()


def _canonical_sentinel(env, helpers):
    bindings = env.root / "bindings.json"
    helpers.write_json(bindings, {
        "bindings": [{"claim_id": "C1", "run_id": env.run_id,
                      "metric": "accuracy", "value": 0.5, "n": 2}],
        "paper_anchor": {"venue": "test-venue", "submission_id": "sub-001"},
    })
    canonical_mod.promote(env.root, stage="submission", bindings_path=bindings, actor_alias="x-dc")
    pointer = env.root / "canonical" / "CANONICAL.json"
    return pointer, pointer.read_bytes()


def test_single_step_sync_supports_exploration_dirty_runs_and_preserves_canonical(
    tmp_path, helpers, monkeypatch,
):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="official")
    canonical_path, canonical_bytes = _canonical_sentinel(SimpleNamespace(root=env.root, run_id=completed.run_id), helpers)
    legacy_log = completed.output_dir / "swanlab_offline" / "run.log"
    legacy_log.parent.mkdir(parents=True, exist_ok=True)
    legacy_log.write_text("loss=0.5\n", encoding="utf-8")
    official_record_path = completed.run_dir / "run_record.json"
    official_record = json.loads(official_record_path.read_text())
    official_record["git_dirty"] = True
    official_record["git_untracked_count"] = 2
    official_record_path.write_text(json.dumps(official_record), encoding="utf-8")
    calls = []

    def runner(command, child_env, cwd, timeout):
        calls.append((list(command), dict(child_env)))
        return 0, "https://example.invalid/runs/synced-id", ""

    for kind in ("quick", "smoke"):
        created = helpers.create_run_with_tag(env, frozen_path, monkeypatch, kind=kind)
        if kind != "official":
            (env.root / "business.py").write_text("dirty = True\n", encoding="utf-8")
            helpers.git_commit(env.root, "dirty exploration baseline")
        state = run_ctx_mod.load_run_state(env.root, created["run_id"])
        record_path = state["run_dir"] / "run_record.json"
        record = json.loads(record_path.read_text())
        record["git_dirty"] = True
        record["git_untracked_count"] = 2
        record_path.write_text(json.dumps(record), encoding="utf-8")
        log = state["output_dir"] / "swanlab" / "run.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("loss=0.5\n", encoding="utf-8")
    result = gate.sync_runs(env.root, runner=runner, secret_provider=_provider(tmp_path))
    assert result["ok"] and result["synced_count"] == 3
    assert all(call[1]["SWANLAB_API_KEY"] == "runtime-test-key" for call in calls)
    assert all("-k" not in call[0] and "--api-key" not in call[0] for call in calls)
    receipts = env.root / "sync" / "receipts.jsonl"
    assert receipts.read_bytes() == (env.root / "sync" / "sync_receipts.jsonl").read_bytes()
    events = run_ctx_mod.read_index_events(env.root)["events"]
    assert sum(event.get("event_type") == "sync_completed" for event in events) == 3
    assert canonical_path.read_bytes() == canonical_bytes
    assert canonical_mod.verify_canonical(env.root)["ok"] is True


def test_sync_dry_run_needs_no_credentials_and_writes_nothing(live_run):
    _write_log(live_run)
    result = gate.sync_runs(
        live_run.env.root, dry_run=True,
        secret_provider=env_mod.SecretProvider(use_keyring=False, environ={}),
        runner=lambda *args: pytest.fail("dry-run executed a subprocess"),
    )
    assert result["ok"] and result["eligible_count"] == 1
    assert not (live_run.env.root / "sync" / "receipts.jsonl").exists()
    assert not any(event.get("event_type") == "sync_completed"
                   for event in run_ctx_mod.read_index_events(live_run.env.root)["events"])


def test_sync_empty_logs_and_missing_credentials_fail_closed(live_run):
    empty = gate.sync_runs(live_run.env.root, secret_provider=live_run.provider,
                           runner=lambda *args: pytest.fail("empty logs executed sync"))
    assert empty["candidates"][0]["reasons"] == ["swanlab_logs_empty"]
    assert empty["candidates"][0]["warnings"]
    _write_log(live_run)
    with pytest.raises(PreconditionError) as exc:
        gate.sync_runs(live_run.env.root,
                       secret_provider=env_mod.SecretProvider(use_keyring=False, environ={}))
    assert exc.value.code == "SECRET_UNAVAILABLE" and exc.value.exit_code == 2


def test_sync_voided_requires_opt_in(live_run):
    _write_log(live_run)
    run_ctx_mod.void_run(live_run.env.root, live_run.run_id, reason="invalid run")
    calls = []
    blocked = gate.sync_runs(live_run.env.root, secret_provider=live_run.provider,
                             runner=lambda *args: calls.append(args) or (0, "", ""))
    assert blocked["candidates"][0]["reasons"] == ["voided"]
    assert not calls
    allowed = gate.sync_runs(live_run.env.root, include_voided=True,
                             secret_provider=live_run.provider,
                             runner=lambda *args: calls.append(args) or (0, "", ""))
    assert allowed["ok"] and allowed["synced_count"] == 1 and len(calls) == 1


@pytest.mark.parametrize("location", ["log", "record"])
def test_sync_secret_patterns_block_external_sync(live_run, location):
    secret = "s" + "k-" + "a" * 24
    if location == "log":
        _write_log(live_run, text=secret + "\n")
    else:
        record_path = live_run.env.root / live_run.created["run_dir"] / "run_record.json"
        record = json.loads(record_path.read_text())
        record["tags"] = [secret]
        record_path.write_text(json.dumps(record), encoding="utf-8")
        _write_log(live_run)
    result = gate.sync_runs(live_run.env.root, secret_provider=live_run.provider,
                            runner=lambda *args: pytest.fail("secret reached SwanLab"))
    assert result["candidates"][0]["reasons"] == ["secret_pattern_detected"]
    assert result["scan_summary"]["secret_pattern_hits"] > 0


def test_sync_incremental_id_uses_argv_but_never_key(live_run):
    _write_log(live_run)
    calls = []
    result = gate.sync_runs(
        live_run.env.root, swanlab_id="incremental-id", secret_provider=live_run.provider,
        runner=lambda command, env, cwd, timeout: calls.append(list(command)) or (0, "", ""),
    )
    assert result["ok"]
    assert "--id" in calls[0] and calls[0][calls[0].index("--id") + 1] == "incremental-id"
    assert "-k" not in calls[0] and "--api-key" not in calls[0]


def test_public_hosts_are_captured_and_propagated(live_run, monkeypatch):
    config_path = live_run.env.root / ".exp-contract.yaml"
    config_path.write_text(
        "schema_version: 1\nproject: paper-x\nswanlab:\n"
        "  api_host: https://api.example.invalid\n"
        "  web_host: https://web.example.invalid\n", encoding="utf-8",
    )
    monkeypatch.setenv("SWANLAB_API_HOST", "https://api.example.invalid")
    monkeypatch.setenv("SWANLAB_WEB_HOST", "https://web.example.invalid")
    env = gate.build_swanlab_env(live_run.env.root, live_run.run_id,
                                 secret_provider=live_run.provider)["env"]
    assert env["SWANLAB_API_HOST"] == "https://api.example.invalid"
    assert env["SWANLAB_WEB_HOST"] == "https://web.example.invalid"
    profile = env_mod.collect_env_profile(
        live_run.env.root, "gpu03", schema=env_mod.DEFAULT_ENV_SCHEMA,
        environ=os.environ, secret_provider=live_run.provider, include_hardware=False,
    )
    assert profile["public"]["SWANLAB_API_HOST"] == "https://api.example.invalid"
    assert profile["public"]["SWANLAB_WEB_HOST"] == "https://web.example.invalid"


def test_cli_exec_and_sync_push_use_controlled_runners(live_run, monkeypatch, capsys):
    monkeypatch.setenv("SWANLAB_API_KEY", "cli-runtime-test-key")
    exec_calls = []
    real_exec = gate.exec_with_swanlab

    def exec_with_runner(*args, **kwargs):
        kwargs["runner"] = lambda command, env, cwd, timeout: exec_calls.append(command) or (0, "", "")
        return real_exec(*args, **kwargs)

    monkeypatch.setattr(gate, "exec_with_swanlab", exec_with_runner)
    assert cli.main(["--exp-root", str(live_run.env.root), "exec", "--run-id", live_run.run_id,
                     "--", "train"]) == 0
    assert exec_calls == [["train"]]
    capsys.readouterr()
    sync_calls = []
    monkeypatch.setattr(gate, "_default_runner", lambda command, env, cwd, timeout:
                        sync_calls.append(command) or (0, "", ""))
    _write_log(live_run)
    assert cli.main(["--exp-root", str(live_run.env.root), "sync", "push", "--force",
                     "--run-id", live_run.run_id]) == 0
    assert "sync" in sync_calls[0]


@pytest.mark.parametrize(("version", "series", "define_metric"), [
    ("0.8.9", False, False), ("0.9.0", True, False),
    ("0.10.0", True, True), ("0.10.5", True, True),
])
def test_doctor_sdk_capability_thresholds(live_run, monkeypatch, version, series, define_metric):
    monkeypatch.setattr(gate.metadata, "version", lambda name: version)
    report = gate.doctor_swanlab(live_run.env.root, secret_provider=live_run.provider)
    checks = {item["name"]: item["ok"] for item in report["checks"]}
    assert checks["run_series"] is series
    assert checks["define_metric"] is define_metric


def test_doctor_offline_and_online_sdk_capabilities(live_run, monkeypatch):
    monkeypatch.setattr(gate.metadata, "version", lambda name: "0.10.5")
    offline = gate.doctor_swanlab(live_run.env.root, secret_provider=live_run.provider,
                                  runner=lambda *args: pytest.fail("offline doctor ran network"))
    assert offline["ok"]
    checks = {item["name"]: item["ok"] for item in offline["checks"]}
    assert checks["run_series"] and checks["define_metric"] and checks["run_histograms"]
    calls = []

    def runner(command, child_env, cwd, timeout):
        calls.append((command, dict(child_env)))
        return 0, "pong", ""

    online = gate.doctor_swanlab(live_run.env.root, online=True, host="https://api.example.invalid",
                                 secret_provider=live_run.provider, runner=runner)
    assert online["ok"]
    assert [call[0][-1] for call in calls] == ["ping", "verify"]
    assert calls[0][1]["SWANLAB_API_HOST"] == "https://api.example.invalid"
    assert all(live_run.provider.get("SWANLAB_API_KEY") not in call[0] for call in calls)
    assert live_run.provider.get("SWANLAB_API_KEY") not in json.dumps(online)
