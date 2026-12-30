"""Tests for CANONICAL evolution/CAS/retraction and environment grading/redaction."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from exp_contract import canonical as canonical_mod
from exp_contract import cli as cli_mod
from exp_contract import env_profile as env_mod
from exp_contract import guards as guards_mod
from exp_contract.guards import PreconditionError, ValidationError


def _runtime_secret(prefix: str = "sk-", width: int = 24) -> str:
    return prefix + "A" * width


def _promote_submission(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path, artifact_rows=2)
    frozen_path, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    completed = helpers.complete_run(env, frozen_path, monkeypatch, kind="official")
    run_id = completed.run_id
    accuracy = completed.eval_result["metrics"]["accuracy"]
    bindings_file = env.root / "bindings" / "v1.json"
    helpers.write_json(
        bindings_file,
        {
            "bindings": [
                {
                    "claim_id": "C1",
                    "run_id": run_id,
                    "metric": "accuracy",
                    "value": accuracy,
                    "n": 2,
                    "figure": "fig2",
                    "table": "tab1",
                }
            ],
            "paper_anchor": {
                "venue": "target-venue",
                "submission_id": "sub-001",
                "anchor_tag": "canonical/v1-submission",
            },
        },
    )
    v1 = canonical_mod.promote(env.root, stage="submission", bindings_path=bindings_file)
    return env, run_id, accuracy, v1


def _retract_submission(tmp_path, helpers, monkeypatch):
    env, run_id, accuracy, _ = _promote_submission(tmp_path, helpers, monkeypatch)
    canonical_mod.promote(env.root, stage="revision", actor_alias="x-dc")
    canonical_mod.retract_run(
        env.root, run_id=run_id, reason="recheck failed", stage="revision", actor_alias="x-dc"
    )
    return env


def _write_decision_pack(helpers, env, run_id, accuracy):
    decision_pack_path = env.root / "canonical" / "decision_pack.json"
    helpers.write_json(
        decision_pack_path,
        {
            "schema_version": 1,
            "snapshot_version": "v1-submission",
            "numbers": [
                {
                    "number_id": "N1",
                    "claim_id": "C1",
                    "run_id": run_id,
                    "metric": "accuracy",
                    "value": accuracy,
                    "n": 2,
                    "unit": "ratio",
                    "figure": "fig2",
                    "table": "tab1",
                }
            ],
            "generated_at_utc": "2026-12-15T12:30:00Z",
        },
    )
    return decision_pack_path


@pytest.fixture
def submission(tmp_path, helpers, monkeypatch):
    env, run_id, accuracy, v1 = _promote_submission(tmp_path, helpers, monkeypatch)
    return SimpleNamespace(env=env, run_id=run_id, accuracy=accuracy, v1=v1)


@pytest.fixture
def retracted_submission(submission):
    env = submission.env
    canonical_mod.promote(env.root, stage="revision", actor_alias="x-dc")
    canonical_mod.retract_run(
        env.root,
        run_id=submission.run_id,
        reason="recheck failed",
        stage="revision",
        actor_alias="x-dc",
    )
    return submission


def test_canonical_promote_creates_immutable_snapshot(submission):
    env = submission.env
    accuracy = submission.accuracy
    assert isinstance(accuracy, float)
    assert submission.v1["version"] == "v1-submission"
    pointer = json.loads((env.root / "canonical" / "CANONICAL.json").read_text(encoding="utf-8"))
    assert pointer["current_version"] == "v1-submission"
    assert pointer["event_seq"] == 1
    snapshot_path = env.root / "canonical" / "snapshots" / "v1-submission.json"
    assert pointer["snapshot_sha256"] == guards_mod.sha256_file(snapshot_path)
    snapshot_bytes = snapshot_path.read_bytes()
    snapshot = json.loads(snapshot_bytes.decode("utf-8"))
    assert snapshot["bindings"][0]["claim_id"] == "C1"
    assert snapshot["bindings"][0]["value"] == accuracy
    assert snapshot["entries"][0]["status"] == "active"
    for forbidden in ("sync_status", "sync_receipt_id", "remote_url"):
        assert forbidden not in snapshot_bytes.decode("utf-8")


def test_canonical_decision_pack_detects_tampering(submission, helpers):
    env = submission.env
    decision_pack_path = _write_decision_pack(
        helpers, env, submission.run_id, submission.accuracy
    )
    command = [
        "verify",
        "--decision-pack",
        "canonical/decision_pack.json",
        "--exp-root",
        str(env.root),
    ]
    assert cli_mod.main(command) == 0
    tampered_pack = json.loads(decision_pack_path.read_text(encoding="utf-8"))
    tampered_pack["numbers"][0]["value"] = 0.99
    helpers.write_json(decision_pack_path, tampered_pack)
    assert cli_mod.main(command) == 1


def test_canonical_revision_preserves_parent_snapshot(submission):
    env = submission.env
    parent_path = env.root / "canonical" / "snapshots" / "v1-submission.json"
    parent_bytes = parent_path.read_bytes()
    revision = canonical_mod.promote(env.root, stage="revision", actor_alias="x-dc")
    assert revision["version"] == "v2-revision"
    assert revision["snapshot"]["parent_version"] == "v1-submission"
    assert parent_path.read_bytes() == parent_bytes
    assert revision["pointer"]["previous_version"] == "v1-submission"
    assert revision["pointer"]["event_seq"] == 2


def test_canonical_retract_marks_run_retracted(retracted_submission):
    env = retracted_submission.env
    snapshot = json.loads(
        (env.root / "canonical" / "snapshots" / "v3-revision.json").read_text(encoding="utf-8")
    )
    entry = snapshot["entries"][0]
    assert entry["status"] == "retracted"
    assert entry["retraction"]["retracted_in"] == "v3-revision"
    assert entry["retraction"]["reason"] == "recheck failed"
    parent_snapshot = json.loads(
        (env.root / "canonical" / "snapshots" / "v2-revision.json").read_text(encoding="utf-8")
    )
    assert parent_snapshot["entries"][0]["status"] == "active"
    event_lines = (env.root / "canonical" / "events.jsonl").read_text(encoding="utf-8").splitlines()
    events = [json.loads(line) for line in event_lines if line.strip()]
    assert [event["seq"] for event in events] == [1, 2, 3, 4]
    assert {event["event_type"] for event in events} >= {"promote", "retract"}
    verified = canonical_mod.verify_canonical(env.root)
    assert verified["ok"] is True, verified["errors"]
    assert verified["version"] == "v3-revision"
    assert verified["event_seq"] == 4


def test_canonical_retracted_run_cannot_be_rebound(retracted_submission):
    env = retracted_submission.env
    submission = retracted_submission
    with pytest.raises(PreconditionError) as exc:
        canonical_mod.promote(
            env.root,
            stage="camera-ready",
            bindings={
                "bindings": [
                    {
                        "claim_id": "C2",
                        "run_id": submission.run_id,
                        "metric": "accuracy",
                        "value": submission.accuracy,
                        "n": 2,
                    }
                ]
            },
        )
    assert exc.value.code == "BINDING_RUN_RETRACTED"
    assert exc.value.exit_code == 2


def test_canonical_cas_conflict_reports_current_version_and_sequence(tmp_path, helpers, monkeypatch):
    env = _retract_submission(tmp_path, helpers, monkeypatch)

    with pytest.raises(PreconditionError) as cas_exc:
        canonical_mod.promote(env.root, stage="camera-ready", expected_event_seq=0)
    assert cas_exc.value.code == "CANONICAL_CAS_CONFLICT"
    assert cas_exc.value.exit_code == 2
    assert cas_exc.value.details["current_version"] == "v3-revision"
    assert cas_exc.value.details["event_seq"] == 4


def test_canonical_snapshot_immutability_rejects_preexisting_content(tmp_path, helpers, monkeypatch):
    env = _retract_submission(tmp_path, helpers, monkeypatch)
    preexisting = env.root / "canonical" / "snapshots" / "v4-camera-ready.json"
    preexisting.write_text('{"version":"v4-camera-ready","tampered":true}\n', encoding="utf-8")

    with pytest.raises(PreconditionError) as immutable_exc:
        canonical_mod.promote(env.root, stage="camera-ready")
    assert immutable_exc.value.code == "SNAPSHOT_IMMUTABLE"
    assert immutable_exc.value.exit_code == 2


def test_canonical_hash_verification_rejects_snapshot_tampering(tmp_path, helpers, monkeypatch):
    env = _retract_submission(tmp_path, helpers, monkeypatch)
    snapshot_path = env.root / "canonical" / "snapshots" / "v3-revision.json"
    snapshot_path.write_bytes(snapshot_path.read_bytes() + b" ")

    broken = canonical_mod.verify_canonical(env.root)
    assert broken["ok"] is False
    with pytest.raises(ValidationError) as hash_exc:
        canonical_mod.get_canonical(env.root)
    assert hash_exc.value.code == "SNAPSHOT_HASH_MISMATCH"


def _environment_schema():
    schema = {
        "schema_version": 1,
        "variables": [
            {"name": "CUDA_VISIBLE_DEVICES", "tier": "public", "required": False, "normalize": "string"},
            {"name": "PUBLIC_NOTE", "tier": "public", "required": False},
            {"name": "MY_API_KEY", "tier": "public", "required": False},
            {"name": "USER_ALIAS_SOURCE", "tier": "fingerprint", "method": "sha256_hex[:8]"},
            {"name": "SWANLAB_API_KEY", "tier": "secret", "record": "presence_only"},
        ],
        "fingerprints": [
            {"id": "host_alias", "source": "hostname", "method": "sha256_hex[:8]"}
        ],
        "hardware": [],
        "dependencies": [],
    }
    return env_mod.validate_env_schema(schema)


@pytest.fixture
def environment_schema():
    return _environment_schema()


@pytest.fixture
def collected_profile(tmp_path, environment_schema):
    exp_root = tmp_path / "exp"
    exp_root.mkdir()
    secret_value = _runtime_secret()
    provider = env_mod.SecretProvider(
        use_keyring=False,
        environ={"EXP_CONTRACT_SECRETS_FILE": str(tmp_path / "missing-secrets.env")},
    )
    moment = datetime(2026, 12, 15, 9, 0, 0, tzinfo=timezone.utc)
    profile = env_mod.collect_env_profile(
        exp_root,
        "gpu03",
        schema=environment_schema,
        environ={
            "CUDA_VISIBLE_DEVICES": "0,1",
            "PUBLIC_NOTE": secret_value,
            "MY_API_KEY": "plain-value-must-not-land",
            "USER_ALIAS_SOURCE": "alice",
            "EXP_NODE_ID": "gpu03",
        },
        now=moment,
        secret_provider=provider,
        include_hardware=False,
    )
    return SimpleNamespace(
        root=exp_root,
        profile=profile,
        secret_value=secret_value,
        moment=moment,
        tmp_path=tmp_path,
    )


def test_env_schema_downgrades_public_secret_names(environment_schema):
    by_name = {entry["name"]: entry for entry in environment_schema["variables"]}
    assert by_name["MY_API_KEY"]["tier"] == "secret"
    assert by_name["MY_API_KEY"]["downgraded_from"] == "public"


def test_env_profile_masks_secret_values(collected_profile):
    profile = collected_profile.profile
    serialized = json.dumps(profile, ensure_ascii=False)
    assert profile["public"]["CUDA_VISIBLE_DEVICES"] == "0,1"
    assert "PUBLIC_NOTE" not in profile["public"]
    assert "MY_API_KEY" not in profile["public"]
    assert profile["secret_presence"]["PUBLIC_NOTE"] is True
    assert profile["secret_presence"]["SWANLAB_API_KEY"] is False
    assert profile["fingerprints"]["USER_ALIAS_SOURCE"] == (
        __import__("hashlib").sha256(b"alice").hexdigest()[:8]
    )
    assert "alice" not in serialized
    assert collected_profile.secret_value not in serialized
    assert "plain-value-must-not-land" not in serialized
    host_alias = profile["fingerprints"]["host_alias"]
    assert isinstance(host_alias, str)
    assert re.fullmatch(r"[0-9a-f]{8,64}", host_alias)


def test_env_profile_records_secret_presence(collected_profile, environment_schema):
    context = collected_profile
    secrets_file = context.tmp_path / "with-secret.env"
    secrets_file.write_text(f"SWANLAB_API_KEY={context.secret_value}\n", encoding="utf-8")
    if os.name == "posix":
        os.chmod(secrets_file, 0o600)
    provider_with_secret = env_mod.SecretProvider(
        use_keyring=False,
        environ={"EXP_CONTRACT_SECRETS_FILE": str(secrets_file)},
    )
    profile_with_secret = env_mod.collect_env_profile(
        context.root,
        "gpu03",
        schema=environment_schema,
        environ={"CUDA_VISIBLE_DEVICES": "0,1"},
        now=context.moment,
        secret_provider=provider_with_secret,
        include_hardware=False,
    )
    assert profile_with_secret["secret_presence"]["SWANLAB_API_KEY"] is True
    assert context.secret_value not in json.dumps(profile_with_secret, ensure_ascii=False)


def test_env_profile_roundtrip(collected_profile):
    context = collected_profile
    profile = context.profile
    digest = env_mod.env_profile_sha256(profile)
    assert env_mod.env_profile_sha256({**profile, "env_profile_sha256": "ignored"}) == digest
    profile_path, written_digest = env_mod.write_env_profile(context.root, profile)
    assert written_digest == digest
    assert profile_path.name == "20261215T090000Z.json"
    assert profile_path.parent == context.root / "env" / "profiles" / "gpu03"
    sidecar = profile_path.with_name("20261215T090000Z.sha256")
    assert sidecar.read_text(encoding="utf-8").strip() == digest
    text = profile_path.read_text(encoding="utf-8")
    assert context.secret_value not in text
    assert "env_profile_sha256" not in json.loads(text)
    loaded, loaded_digest, loaded_path = env_mod.load_env_profile(
        context.root, "gpu03", sha256=digest
    )
    assert loaded_digest == digest
    assert loaded_path == profile_path
    assert loaded["node_id"] == "gpu03"


def test_env_profile_rejects_digest_mismatch(collected_profile):
    context = collected_profile
    profile = context.profile
    env_mod.write_env_profile(context.root, profile)
    with pytest.raises(PreconditionError) as exc:
        env_mod.load_env_profile(context.root, "gpu03", sha256="0" * 64)
    assert exc.value.code == "ENV_PROFILE_MISMATCH"


def test_env_schema_rejects_unsupported_version():
    with pytest.raises(PreconditionError) as exc:
        env_mod.validate_env_schema({"schema_version": 2, "variables": []})
    assert exc.value.code == "SCHEMA_VERSION_UNSUPPORTED"
    assert exc.value.exit_code == 2


@pytest.mark.parametrize(
    ("name", "relative_path", "expected_value"),
    [
        ("DATA_PATH", Path("data/file.csv"), "<WORKSPACE>/data/file.csv"),
        ("HOME_PATH", Path("notes.txt"), "<HOME>/notes.txt"),
    ],
)
def test_public_sanitization_masks_paths(tmp_path, name, relative_path, expected_value):
    home = tmp_path / "fakehome"
    exp_root = tmp_path / "exp"
    home.mkdir()
    exp_root.mkdir()
    base = home if name == "HOME_PATH" else exp_root
    sanitized = env_mod.sanitize_public_entry(
        name, str(base / relative_path), exp_root=exp_root, home=home
    )
    assert sanitized["kept"] is True
    assert sanitized["value"] == expected_value


def test_path_masking_hides_absolute_drive(tmp_path):
    home = tmp_path / "fakehome"
    exp_root = tmp_path / "exp"
    home.mkdir()
    exp_root.mkdir()
    drive_value = "D" + ":" + "\\datasets\\raw.bin"
    masked = env_mod.mask_sensitive_paths(drive_value, exp_root=exp_root, home=home)
    assert masked == "<PATH>"


def test_public_sanitization_downgrades_secret_values(tmp_path):
    home = tmp_path / "fakehome"
    exp_root = tmp_path / "exp"
    home.mkdir()
    exp_root.mkdir()
    secret_value = _runtime_secret()
    downgraded = env_mod.sanitize_public_entry(
        "PUBLIC_NOTE", secret_value, exp_root=exp_root, home=home
    )
    assert downgraded["kept"] is False
    assert downgraded["tier"] == "secret"
    assert downgraded["reason"] == "secret-pattern"
    assert "api-key" in downgraded["categories"]
    assert secret_value not in json.dumps(downgraded)


def test_public_sanitization_rejects_sensitive_names(tmp_path):
    sensitive_name = env_mod.sanitize_public_entry(
        "MY_API_KEY", "some-value", exp_root=tmp_path, home=tmp_path
    )
    assert sensitive_name["kept"] is False
    assert sensitive_name["reason"] == "sensitive-name"


@pytest.fixture
def secrets_provider(tmp_path):
    key_name = "SWAN" + "LAB_API_KEY"
    secret_value = "plain-" + "secret-value-123456"
    secrets_file = tmp_path / "secrets.env"
    secrets_file.write_text(
        f"# local secrets\n{key_name}={secret_value}\nOTHER_KEY='quoted-value'\n",
        encoding="utf-8",
    )
    if os.name == "posix":
        os.chmod(secrets_file, 0o600)
    provider = env_mod.SecretProvider(
        use_keyring=False, environ={"EXP_CONTRACT_SECRETS_FILE": str(secrets_file)}
    )
    return SimpleNamespace(
        provider=provider,
        key_name=key_name,
        secret_value=secret_value,
        tmp_path=tmp_path,
    )


def test_secret_provider_reads_secrets_file(secrets_provider):
    context = secrets_provider
    provider = context.provider
    assert provider.get(context.key_name) == context.secret_value
    assert provider.get("OTHER_KEY") == "quoted-value"
    assert provider.has(context.key_name) is True
    assert provider.source_of(context.key_name) == "secrets_file"


def test_secret_provider_injects_without_mutating_environment(secrets_provider):
    context = secrets_provider
    base_env = {"KEEP": "1"}
    injected = context.provider.inject([context.key_name], base_env=base_env)
    assert injected[context.key_name] == context.secret_value
    assert injected["KEEP"] == "1"
    assert context.key_name not in base_env
    assert context.key_name not in os.environ or os.environ.get(context.key_name) != context.secret_value


def test_secret_provider_reports_missing_file(secrets_provider):
    missing_path = secrets_provider.tmp_path / "absent.env"
    missing = env_mod.SecretProvider(
        use_keyring=False, environ={"EXP_CONTRACT_SECRETS_FILE": str(missing_path)}
    )
    assert missing.get(secrets_provider.key_name) is None
    assert env_mod.check_secrets_file_permissions(missing_path) == (
        False,
        "secrets-file-missing",
    )


def test_secret_findings_redact_values():
    token = _runtime_secret()
    text = "\n".join(
        [
            "header",
            "leak " + token,
            "api_" + "key" + ' = "' + token + '"',
            "Bearer " + "C" * 24,
            "-----BEGIN " + "PRIVATE KEY-----",
            "body",
        ]
    )
    findings = guards_mod.find_secret_findings(text, path="sample.txt")
    categories = {item.category for item in findings}
    assert {"api-key", "secret-assignment", "bearer-token", "private-key"} <= categories
    assert all(item.line > 0 and item.path == "sample.txt" for item in findings)
    serialized_findings = json.dumps([item.to_dict() for item in findings], ensure_ascii=False)
    assert token not in serialized_findings
    assert "C" * 24 not in serialized_findings


@pytest.mark.parametrize(
    "category", ["api-key", "bearer-token", "secret-assignment", "private-key"]
)
def test_redact_text_marks_secret_categories(category):
    text = "\n".join(
        [
            "leak " + _runtime_secret(),
            "api_" + "key" + ' = "' + _runtime_secret() + '"',
            "Bearer " + "C" * 24,
            "-----BEGIN " + "PRIVATE KEY-----",
        ]
    )
    redacted = guards_mod.redact_text(text)
    assert f"[REDACTED:{category}]" in redacted
    assert _runtime_secret() not in redacted
    assert "C" * 24 not in redacted


def test_secret_scan_allows_environment_reference():
    assert guards_mod.find_secret_findings('api_key = "${MY_API_KEY}"') == []


def test_redact_absolute_paths_masks_home_and_drive(tmp_path):
    home = tmp_path / "fakehome"
    home.mkdir()
    drive_text = "D" + ":" + "\\data\\set.csv"
    masked = guards_mod.redact_absolute_paths(f"at {home}/a.txt and {drive_text}", home=home)
    assert str(home) not in masked
    assert "<HOME>/a.txt" in masked
    assert "<PATH>" in masked
