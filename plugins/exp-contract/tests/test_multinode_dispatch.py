"""单仓多机派发前置校验、轻量回流导出与 merge_inbox 自动化测试。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from exp_contract import cli as cli_mod
from exp_contract import dispatch as dispatch_mod
from exp_contract import env_profile as env_mod
from exp_contract import guards as guards_mod
from exp_contract import run_ctx as run_ctx_mod


def _write_node_profile_and_probe(
    exp_root: Path,
    *,
    node_id: str,
    git_commit: str,
    git_dirty: bool = False,
    git_untracked_count: int = 0,
    hardware: dict | None = None,
    dependencies: dict | None = None,
    public: dict | None = None,
    captured_at_utc: str = "2026-12-25T00:00:00Z",
) -> tuple[Path, str, Path]:
    profile = {
        "schema_version": 1,
        "node_id": node_id,
        "captured_at_utc": captured_at_utc,
        "public": dict(public if public is not None else {"EXP_NODE_ID": node_id, "OMP_NUM_THREADS": "8"}),
        "fingerprints": {"host_alias": f"host-{node_id}"},
        "hardware": dict(
            hardware
            if hardware is not None
            else {
                "gpu_model": "RTX 4090",
                "gpu_count": 1,
                "driver_version": "550.54",
                "cuda_version": "12.4",
                "cpu_count": 16,
                "os_name": "Linux",
                "os_arch": "x86_64",
            }
        ),
        "dependencies": dict(
            dependencies
            if dependencies is not None
            else {
                "python_version": "3.11.9",
                "uv_version": "0.5.0",
                "uv_lock_sha256": "a" * 64,
                "packages_summary": "sha256:0123456789abcdef",
            }
        ),
        "secret_presence": {"SWANLAB_API_KEY": True},
    }
    profile_path, digest = env_mod.write_env_profile(exp_root, profile)
    probe_path = exp_root / "env" / "probes" / f"{node_id}.json"
    probe_path.parent.mkdir(parents=True, exist_ok=True)
    guards_mod.atomic_write_json(
        probe_path,
        {
            "schema_version": 1,
            "node_id": node_id,
            "probed_at_utc": captured_at_utc,
            "git_commit": git_commit,
            "git_dirty": git_dirty,
            "git_untracked_count": git_untracked_count,
            "sidecar_untracked_count": 0,
            "env_profile_sha256": digest,
            "profile_path": profile_path.relative_to(exp_root).as_posix(),
        },
    )
    return profile_path, digest, probe_path


def _register_nodes(exp_root: Path, node_ids: list[str]) -> None:
    lines = ["nodes:"] + [f"  - node_id: {nid}" for nid in node_ids]
    target = exp_root / "env" / "nodes.yaml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# merge_inbox 与 export_inbox 测试
# ---------------------------------------------------------------------------


def test_merge_inbox_dedup_ordering_conflicts_and_invalid_lines(tmp_path, helpers):
    env = helpers.create_exp_repo(tmp_path)
    inbox_path = env.root / "runs" / "inbox" / "gpu02.jsonl"
    inbox_path.parent.mkdir(parents=True, exist_ok=True)

    evt_later = {
        "schema_version": 1,
        "event_id": "evt-20261225T000020Z-gpu02-bbbbbbbb",
        "event_type": "run_finished",
        "ts_utc": "2026-12-25T00:00:20Z",
        "run_id": "20261225T000010Z-gpu02-sft-" + "1" * 32,
        "node_id": "gpu02",
        "status": "succeeded",
    }
    evt_earlier = {
        "schema_version": 1,
        "event_id": "evt-20261225T000010Z-gpu02-aaaaaaaa",
        "event_type": "run_created",
        "ts_utc": "2026-12-25T00:00:10Z",
        "run_id": "20261225T000010Z-gpu02-sft-" + "1" * 32,
        "node_id": "gpu02",
        "status": "created",
    }
    evt_missing_id = {
        "schema_version": 1,
        "event_type": "run_started",
        "ts_utc": "2026-12-25T00:00:15Z",
    }
    inbox_path.write_text(
        "\n".join(
            [
                json.dumps(evt_later),
                "not-a-json-line",
                json.dumps(["not-a-dict"]),
                json.dumps(evt_earlier),
                json.dumps(evt_missing_id),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    report = run_ctx_mod.merge_inbox(env.root, inbox_path, node_id="gpu01")
    assert report["incoming_count"] == 3
    assert report["merged_count"] == 2
    assert report["duplicate_count"] == 0
    assert report["conflict_count"] == 1
    assert report["conflicts"][0]["code"] == "missing_event_id"
    assert report["invalid_lines"] == [2, 3]
    assert report["clock_offset_estimate_seconds"] is not None
    assert (env.root / report["report_path"]).is_file()

    # 确认按 (ts_utc, event_id) 升序落盘
    merged_events = [
        item
        for item in run_ctx_mod.read_index_events(env.root)["events"]
        if item.get("event_type") != "index_header"
    ]
    assert [item["event_id"] for item in merged_events] == [
        evt_earlier["event_id"],
        evt_later["event_id"],
    ]

    # 再次合并相同有效事件应幂等去重，且篡改内容/重复 run_created 应报冲突
    tampered = dict(evt_later, status="failed")
    dup_run_created = {
        "schema_version": 1,
        "event_id": "evt-20261225T000030Z-gpu02-cccccccc",
        "event_type": "run_created",
        "ts_utc": "2026-12-25T00:00:30Z",
        "run_id": evt_earlier["run_id"],
        "node_id": "gpu02",
        "status": "created",
    }
    second_inbox = env.root / "runs" / "inbox" / "gpu02-second.jsonl"
    second_inbox.write_text(
        "\n".join(
            [
                json.dumps(evt_earlier),
                json.dumps(tampered),
                json.dumps(dup_run_created),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    second_report = run_ctx_mod.merge_inbox(env.root, second_inbox, node_id="gpu01")
    assert second_report["merged_count"] == 0
    assert second_report["duplicate_count"] == 1
    assert second_report["conflict_count"] == 2
    assert {item["code"] for item in second_report["conflicts"]} == {
        "event_conflict",
        "run_id_conflict",
    }


def test_merge_inbox_missing_file_and_cli_fail_on_conflict(tmp_path, helpers, capsys):
    env = helpers.create_exp_repo(tmp_path)
    with pytest.raises(guards_mod.PreconditionError) as exc_info:
        run_ctx_mod.merge_inbox(env.root, Path("runs/inbox/nonexistent.jsonl"))
    assert exc_info.value.code == "INBOX_MISSING"

    bad_inbox = env.root / "runs" / "inbox" / "bad.jsonl"
    bad_inbox.parent.mkdir(parents=True, exist_ok=True)
    bad_inbox.write_text("{broken-json\n", encoding="utf-8")

    # 默认兼容退出码 0，带 --fail-on-conflict 时返回 1
    assert cli_mod.main(["--exp-root", str(env.root), "merge", "--inbox", str(bad_inbox)]) == 0
    capsys.readouterr()
    assert (
        cli_mod.main(
            ["--exp-root", str(env.root), "merge", "--inbox", str(bad_inbox), "--fail-on-conflict"]
        )
        == 1
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["invalid_lines"] == [1]


def test_export_inbox_and_merge_roundtrip(tmp_path, helpers, monkeypatch, capsys):
    worker = helpers.create_exp_repo(tmp_path / "worker")
    frozen_path, frozen = helpers.precheck_and_freeze(worker, monkeypatch, level="official")
    helpers.create_run_with_tag(worker, frozen_path, monkeypatch, kind="smoke", node_id="gpu01")
    created_gpu02 = helpers.create_run_with_tag(
        worker, frozen_path, monkeypatch, kind="smoke", node_id="gpu02"
    )

    rc = cli_mod.main(
        ["--exp-root", str(worker.root), "ledger", "export-inbox", "--node-id", "gpu02"]
    )
    assert rc == 0
    exported = json.loads(capsys.readouterr().out)
    assert exported["ok"] is True
    assert exported["node_id"] == "gpu02"
    assert exported["event_count"] >= 2
    inbox_file = worker.root / exported["inbox_path"]
    assert inbox_file.is_file()

    # 确认只导出了 gpu02 事件，不包含 gpu01 或 index_header
    lines = [json.loads(line) for line in inbox_file.read_text(encoding="utf-8").splitlines() if line]
    assert all(item["node_id"] == "gpu02" for item in lines)
    assert all(item["event_type"] != "index_header" for item in lines)

    # 在主控仓库合并该 inbox，再重复合并验证幂等
    coordinator = helpers.create_exp_repo(tmp_path / "coord")
    first = run_ctx_mod.merge_inbox(coordinator.root, inbox_file, node_id="coord01")
    assert first["merged_count"] == exported["event_count"]
    assert first["conflict_count"] == 0
    runs = run_ctx_mod.project_runs(run_ctx_mod.read_index_events(coordinator.root)["events"])
    assert created_gpu02["run_id"] in runs
    assert runs[created_gpu02["run_id"]]["node_id"] == "gpu02"

    second = run_ctx_mod.merge_inbox(coordinator.root, inbox_file, node_id="coord01")
    assert second["merged_count"] == 0
    assert second["duplicate_count"] == exported["event_count"]


# ---------------------------------------------------------------------------
# dispatch probe / check / plan 测试
# ---------------------------------------------------------------------------


def test_dispatch_probe_writes_sidecar_without_dirtying_git(tmp_path, helpers, capsys):
    env = helpers.create_exp_repo(tmp_path)
    before = guards_mod.collect_git_state(env.root, exp_root=env.root)
    assert before["git_dirty"] is False
    assert before["git_untracked_count"] == 0

    rc = cli_mod.main(["--exp-root", str(env.root), "dispatch", "probe", "--node-id", "gpu01"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["probe_path"] == "env/probes/gpu01.json"
    assert out["probe"]["git_commit"] == before["git_commit"]
    assert out["probe"]["git_dirty"] is False
    assert (env.root / "env/probes/gpu01.json").is_file()

    # env/probes/<node_id>.json 与 env/profiles/ 均属于受控侧车，不应污染业务未跟踪计数
    after = guards_mod.collect_git_state(env.root, exp_root=env.root)
    assert after["git_dirty"] is False
    assert after["git_untracked_count"] == 0


def test_dispatch_check_hardware_warning_vs_strict_mode(tmp_path, helpers, monkeypatch, capsys):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, frozen = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    commit = frozen["git_commit"]
    monkeypatch.setattr(
        guards_mod,
        "verify_signed_tag",
        lambda root, tag, expected_commit=None: {"verified": True, "tag": tag, "commit": commit},
    )
    _register_nodes(env.root, ["gpu01", "gpu02"])
    _write_node_profile_and_probe(
        env.root,
        node_id="gpu01",
        git_commit=commit,
        hardware={"gpu_model": "RTX 4090", "gpu_count": 1, "os_name": "Linux"},
        public={"EXP_NODE_ID": "gpu01", "CUDA_VISIBLE_DEVICES": "0", "OMP_NUM_THREADS": "8"},
    )
    _write_node_profile_and_probe(
        env.root,
        node_id="gpu02",
        git_commit=commit,
        hardware={"gpu_model": "A800-SXM4-80GB", "gpu_count": 4, "os_name": "Linux"},
        public={"EXP_NODE_ID": "gpu02", "CUDA_VISIBLE_DEVICES": "0,1,2,3", "OMP_NUM_THREADS": "8"},
    )

    # 默认策略：软件依赖与非节点专属公开变量一致，硬件差异仅告警不阻断
    rc = cli_mod.main(
        [
            "--exp-root",
            str(env.root),
            "dispatch",
            "check",
            "--prereg",
            str(frozen_path),
            "--node",
            "gpu01",
            "--node",
            "gpu02",
        ]
    )
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    assert report["errors"] == []
    assert any(item["code"] == "NODE_HARDWARE_DIFF" for item in report["warnings"])

    # --strict-hardware：硬件差异升级为阻断
    rc_strict = cli_mod.main(
        [
            "--exp-root",
            str(env.root),
            "dispatch",
            "check",
            "--prereg",
            str(frozen_path),
            "--node",
            "gpu01",
            "--node",
            "gpu02",
            "--strict-hardware",
        ]
    )
    assert rc_strict == 1
    strict_report = json.loads(capsys.readouterr().out)
    assert strict_report["ok"] is False
    assert any(item["code"] == "NODE_HARDWARE_DIFF" for item in strict_report["errors"])


@pytest.mark.parametrize(
    ("scenario", "expected_code"),
    [
        ("dirty_tree", "NODE_GIT_DIRTY"),
        ("commit_mismatch", "NODE_GIT_COMMIT_MISMATCH"),
        ("dep_mismatch", "NODE_DEPENDENCY_MISMATCH"),
        ("public_env_mismatch", "NODE_PUBLIC_ENV_MISMATCH"),
        ("unregistered", "NODE_UNREGISTERED"),
        ("missing_probe", "NODE_PROBE_MISSING"),
    ],
)
def test_dispatch_check_blocking_rules(tmp_path, helpers, monkeypatch, scenario, expected_code):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, frozen = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    commit = frozen["git_commit"]
    monkeypatch.setattr(
        guards_mod,
        "verify_signed_tag",
        lambda root, tag, expected_commit=None: {"verified": True, "tag": tag, "commit": commit},
    )
    _register_nodes(env.root, ["gpu01"] if scenario == "unregistered" else ["gpu01", "gpu02"])
    _write_node_profile_and_probe(env.root, node_id="gpu01", git_commit=commit)

    if scenario == "dirty_tree":
        _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit, git_dirty=True)
    elif scenario == "commit_mismatch":
        _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit="deadbeef" * 5)
    elif scenario == "dep_mismatch":
        _write_node_profile_and_probe(
            env.root,
            node_id="gpu02",
            git_commit=commit,
            dependencies={
                "python_version": "3.12.0",
                "uv_lock_sha256": "b" * 64,
                "packages_summary": "sha256:fedcba9876543210",
            },
        )
    elif scenario == "public_env_mismatch":
        _write_node_profile_and_probe(
            env.root,
            node_id="gpu02",
            git_commit=commit,
            public={"EXP_NODE_ID": "gpu02", "OMP_NUM_THREADS": "32"},
        )
    elif scenario == "unregistered":
        _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit)
    elif scenario == "missing_probe":
        pass

    result = dispatch_mod.check_dispatch(
        env.root,
        frozen_path,
        nodes=["gpu01", "gpu02"],
        kind="official",
    )
    assert result["ok"] is False
    assert any(item["code"] == expected_code for item in result["errors"])


def test_dispatch_plan_generates_deterministic_commands_and_blocks_on_check_failure(
    tmp_path, helpers, monkeypatch, capsys
):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, frozen = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    commit = frozen["git_commit"]
    monkeypatch.setattr(
        guards_mod,
        "verify_signed_tag",
        lambda root, tag, expected_commit=None: {"verified": True, "tag": tag, "commit": commit},
    )
    _register_nodes(env.root, ["gpu01", "gpu02"])
    _write_node_profile_and_probe(env.root, node_id="gpu01", git_commit=commit)
    _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit)

    plan_out = env.root / "outputs" / "dispatch-plan.json"
    rc = cli_mod.main(
        [
            "--exp-root",
            str(env.root),
            "dispatch",
            "plan",
            "--prereg",
            str(frozen_path),
            "--node",
            "gpu01",
            "--node",
            "gpu02",
            "--shards",
            "3",
            "--stage",
            "eval",
            "--command",
            "python train.py --shard {segment_key} --idx {shard_index}/{shard_total}",
            "--seed",
            "42",
            "--out",
            str(plan_out),
        ]
    )
    assert rc == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["ok"] is True
    assert len(plan["assignments"]) == 3
    assert [item["node_id"] for item in plan["assignments"]] == ["gpu01", "gpu02", "gpu01"]
    assert [item["segment_key"] for item in plan["assignments"]] == [
        "shard-000",
        "shard-001",
        "shard-002",
    ]
    assert "--seed 42" in plan["assignments"][0]["run_command"]
    assert "python train.py --shard shard-000 --idx 0/3" in plan["assignments"][0]["exec_command"]
    assert "ledger export-inbox --node-id gpu02" in plan["assignments"][1]["export_inbox_command"]
    assert "merge --inbox runs/inbox/gpu02.jsonl" in plan["assignments"][1]["merge_command"]
    assert plan_out.is_file()

    # 节点变脏后，plan 应在前置校验阶段直接阻断，不输出 assignments
    _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit, git_dirty=True)
    rc_fail = cli_mod.main(
        [
            "--exp-root",
            str(env.root),
            "dispatch",
            "plan",
            "--prereg",
            str(frozen_path),
            "--node",
            "gpu01",
            "--node",
            "gpu02",
        ]
    )
    assert rc_fail == 1
    failed = json.loads(capsys.readouterr().out)
    assert failed["ok"] is False
    assert failed["assignments"] == []


def test_dispatch_check_rejects_missing_frozen_commit_and_missing_dependencies(
    tmp_path, helpers, monkeypatch
):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, frozen = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    commit = frozen["git_commit"]
    monkeypatch.setattr(
        guards_mod,
        "verify_signed_tag",
        lambda root, tag, expected_commit=None: {"verified": True, "tag": tag, "commit": commit},
    )
    _register_nodes(env.root, ["gpu01", "gpu02"])

    # 两节点都缺失 uv_lock_sha256 / python_version 时不得静默通过
    missing_deps = {"python_version": None, "uv_lock_sha256": None, "packages_summary": ""}
    _write_node_profile_and_probe(env.root, node_id="gpu01", git_commit=commit, dependencies=missing_deps)
    _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit, dependencies=missing_deps)
    res_missing = dispatch_mod.check_dispatch(env.root, frozen_path, nodes=["gpu01", "gpu02"])
    assert res_missing["ok"] is False
    assert any(item["code"] == "NODE_DEPENDENCY_MISSING" for item in res_missing["errors"])

    # 冻结记录缺少 git_commit 时 official 校验必须拒绝
    broken_frozen = dict(frozen)
    broken_frozen.pop("git_commit", None)
    frozen_path.write_text(json.dumps(broken_frozen, indent=2) + "\n", encoding="utf-8")
    _write_node_profile_and_probe(env.root, node_id="gpu01", git_commit=commit)
    _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit)
    res_frozen = dispatch_mod.check_dispatch(env.root, frozen_path, nodes=["gpu01", "gpu02"])
    assert res_frozen["ok"] is False
    assert any(item["code"] == "FROZEN_GIT_COMMIT_INVALID" for item in res_frozen["errors"])


def test_dispatch_check_strict_probe_types_profile_node_mismatch_and_fingerprint_conflict(
    tmp_path, helpers, monkeypatch
):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, frozen = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    commit = frozen["git_commit"]
    monkeypatch.setattr(
        guards_mod,
        "verify_signed_tag",
        lambda root, tag, expected_commit=None: {"verified": True, "tag": tag, "commit": commit},
    )
    _register_nodes(env.root, ["gpu01", "gpu02"])
    _write_node_profile_and_probe(env.root, node_id="gpu01", git_commit=commit)

    # 非法 git_untracked_count 类型（bool/str/负数）应全部触发 NODE_GIT_DIRTY
    _, digest_g2, probe_g2 = _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit)
    for bad_count in (False, "0", -1):
        probe_data = json.loads(probe_g2.read_text(encoding="utf-8"))
        probe_data["git_untracked_count"] = bad_count
        probe_g2.write_text(json.dumps(probe_data) + "\n", encoding="utf-8")
        res = dispatch_mod.check_dispatch(env.root, frozen_path, nodes=["gpu01", "gpu02"])
        assert res["ok"] is False
        assert any(item["code"] == "NODE_GIT_DIRTY" for item in res["errors"])

    # 复制 gpu01 画像到 gpu02 目录导致 profile.node_id 错配 -> NODE_ENV_PROFILE_MISMATCH
    wrong_profile = {
        "schema_version": 1,
        "node_id": "gpu01",
        "captured_at_utc": "2026-12-25T00:05:00Z",
        "public": {"EXP_NODE_ID": "gpu01"},
        "fingerprints": {},
        "hardware": {"gpu_model": "RTX 4090", "os_name": "Linux"},
        "dependencies": {
            "python_version": "3.11.9",
            "uv_lock_sha256": "a" * 64,
            "packages_summary": "sha256:0123456789abcdef",
        },
        "secret_presence": {},
    }
    wrong_path = env.root / "env" / "profiles" / "gpu02" / "20261225T000500Z.json"
    guards_mod.atomic_write_json(wrong_path, wrong_profile)
    wrong_sha = env_mod.env_profile_sha256(wrong_profile)
    probe_data = json.loads(probe_g2.read_text(encoding="utf-8"))
    probe_data["git_untracked_count"] = 0
    probe_data["env_profile_sha256"] = wrong_sha
    probe_g2.write_text(json.dumps(probe_data) + "\n", encoding="utf-8")
    res_mismatch = dispatch_mod.check_dispatch(env.root, frozen_path, nodes=["gpu01", "gpu02"])
    assert res_mismatch["ok"] is False
    assert any(item["code"] == "NODE_ENV_PROFILE_MISMATCH" for item in res_mismatch["errors"])

    # 同 node_id 写入不同硬件画像 -> NODE_FINGERPRINT_CONFLICT
    _write_node_profile_and_probe(
        env.root,
        node_id="gpu01",
        git_commit=commit,
        hardware={"gpu_model": "A100", "os_name": "Linux"},
        captured_at_utc="2026-12-25T01:00:00Z",
    )
    res_conflict = dispatch_mod.check_dispatch(env.root, frozen_path, nodes=["gpu01"])
    assert res_conflict["ok"] is False
    assert any(item["code"] == "NODE_FINGERPRINT_CONFLICT" for item in res_conflict["errors"])


def test_dispatch_plan_secret_scan_shell_escaping_and_cross_node_smoke_drift(
    tmp_path, helpers, monkeypatch, capsys
):
    env = helpers.create_exp_repo(tmp_path)
    frozen_path, frozen = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    commit = frozen["git_commit"]
    _register_nodes(env.root, ["gpu01", "gpu02"])
    _write_node_profile_and_probe(env.root, node_id="gpu01", git_commit=commit)
    _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit="1234567890abcdef" * 2)

    # 非 official 级别同样阻断跨节点 git_commit 漂移
    res_drift = dispatch_mod.check_dispatch(
        env.root, frozen_path, nodes=["gpu01", "gpu02"], kind="smoke"
    )
    assert res_drift["ok"] is False
    assert any(item["code"] == "CROSS_NODE_GIT_COMMIT_DRIFT" for item in res_drift["errors"])

    # 统一 commit 后测试秘密扫描阻断与 pwsh/sh 转义 + run_argv
    _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit)
    secret_out = env.root / "outputs" / "secret-plan.json"
    fake_secret = "ghp_" + "A" * 36
    rc_secret = cli_mod.main(
        [
            "--exp-root",
            str(env.root),
            "dispatch",
            "plan",
            "--prereg",
            str(frozen_path),
            "--kind",
            "smoke",
            "--node",
            "gpu01",
            "--command",
            f"python train.py --token {fake_secret}",
            "--out",
            str(secret_out),
        ]
    )
    assert rc_secret == 2
    err_stdout = capsys.readouterr().out
    assert fake_secret not in err_stdout
    assert "SECRET_DETECTED" in err_stdout
    assert not secret_out.exists()

    # 失败路径（探针非法字段含明文密钥）同样不得绕过秘密扫描
    _, _, probe_g2 = _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit)
    tampered_probe = json.loads(probe_g2.read_text(encoding="utf-8"))
    tampered_probe["git_untracked_count"] = fake_secret
    probe_g2.write_text(json.dumps(tampered_probe) + "\n", encoding="utf-8")
    rc_fail_secret = cli_mod.main(
        [
            "--exp-root",
            str(env.root),
            "dispatch",
            "plan",
            "--prereg",
            str(frozen_path),
            "--kind",
            "smoke",
            "--node",
            "gpu01",
            "--node",
            "gpu02",
        ]
    )
    assert rc_fail_secret == 2
    fail_err_stdout = capsys.readouterr().out
    assert fake_secret not in fail_err_stdout
    assert "SECRET_DETECTED" in fail_err_stdout
    _write_node_profile_and_probe(env.root, node_id="gpu02", git_commit=commit)

    # 重复 --shard-key 报错
    rc_dup = cli_mod.main(
        [
            "--exp-root",
            str(env.root),
            "dispatch",
            "plan",
            "--prereg",
            str(frozen_path),
            "--kind",
            "smoke",
            "--node",
            "gpu01",
            "--shard-key",
            "s0",
            "--shard-key",
            "s0",
        ]
    )
    assert rc_dup == 1
    capsys.readouterr()

    # PowerShell 与 POSIX shell 转义差异及结构化 run_argv
    plan_pwsh = dispatch_mod.build_dispatch_plan(
        env.root,
        frozen_path,
        nodes=["gpu01"],
        kind="smoke",
        shell="pwsh",
        project="lab's project",
    )
    assert plan_pwsh["ok"] is True
    assert "'lab''s project'" in plan_pwsh["assignments"][0]["run_command"]
    assert "lab's project" in plan_pwsh["assignments"][0]["run_argv"]

    plan_sh = dispatch_mod.build_dispatch_plan(
        env.root,
        frozen_path,
        nodes=["gpu01"],
        kind="smoke",
        shell="sh",
        project="lab's project",
    )
    assert plan_sh["ok"] is True
    assert plan_sh["shell"] == "sh"
    assert "'lab'\"'\"'s project'" in plan_sh["assignments"][0]["run_command"]


def test_export_inbox_since_and_no_archive_filters(tmp_path, helpers):
    env = helpers.create_exp_repo(tmp_path)
    archive_dir = env.root / "runs" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    archived_evt = {
        "schema_version": 1,
        "event_id": "evt-20261224T000000Z-gpu01-aaaaaaaa",
        "event_type": "run_created",
        "ts_utc": "2026-12-24T00:00:00Z",
        "run_id": "20261224T000000Z-gpu01-sft-" + "a" * 32,
        "node_id": "gpu01",
    }
    (archive_dir / "index-20261224T000000Z-0001.jsonl").write_text(
        json.dumps(archived_evt) + "\n", encoding="utf-8"
    )
    active_evt = {
        "schema_version": 1,
        "event_id": "evt-20261225T000000Z-gpu01-bbbbbbbb",
        "event_type": "run_finished",
        "ts_utc": "2026-12-25T00:00:00Z",
        "run_id": "20261224T000000Z-gpu01-sft-" + "a" * 32,
        "node_id": "gpu01",
    }
    index_file = env.root / "runs" / "index.jsonl"
    index_file.parent.mkdir(parents=True, exist_ok=True)
    index_file.write_text(json.dumps(active_evt) + "\n", encoding="utf-8")

    # 含归档导出全部 2 条
    res_all = run_ctx_mod.export_inbox(env.root, node_id="gpu01", include_archive=True)
    assert res_all["event_count"] == 2

    # --no-archive 仅导出活动索引 1 条
    res_no_arch = run_ctx_mod.export_inbox(
        env.root, node_id="gpu01", include_archive=False, out_path=tmp_path / "no_arch.jsonl"
    )
    assert res_no_arch["event_count"] == 1

    # --since 过滤只保留 2026-12-25 之后的事件
    res_since = run_ctx_mod.export_inbox(
        env.root,
        node_id="gpu01",
        since="2026-12-25T00:00:00Z",
        out_path=tmp_path / "since.jsonl",
    )
    assert res_since["event_count"] == 1

