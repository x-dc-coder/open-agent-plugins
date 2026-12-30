"""Issue #61 regression scenarios: @k gates and authoritative blocking chain."""

from __future__ import annotations

import json

import pytest

from exp_contract import canonical, prereg, run_ctx
from exp_contract.guards import PreconditionError, ValidationError


@pytest.mark.parametrize(
    "expression,expected",
    [
        ("metrics.hit@5 >= 0.65", True),
        ('metrics["real_412_hit@5"] >= 0.65', True),
        ("metrics['hit@5'] >= 0.65", True),
        ("metrics.hit_at_5 >= 0.65", True),
        ("metrics.hit@5 >= 0.65 and params['batch-size'] >= 8", True),
        ("metrics.model.lr >= 0.1", True),
        ('{"op": ">=", "left": "metrics.hit@5", "right": 0.65}', True),
    ],
)
def test_gate_expression_at_subscript_and_alias(expression, expected):
    context = {
        "metrics": {"hit@5": 0.7, "real_412_hit@5": 0.7, "model": {"lr": 0.2}},
        "params": {"batch-size": 8},
    }
    assert run_ctx.evaluate_gate_condition(expression, context) is expected


def test_gate_alias_ambiguity_and_bad_syntax_are_rejected():
    assert run_ctx.resolve_gate_reference("metrics.hit_at_5", {"metrics": {"hit@5": 1, "hit_at_5": 2}}) == 2
    for expression in ("", "metrics.hit@5 >=", "(metrics.hit@5 > 1", "metrics.hit@5 $ 1"):
        with pytest.raises(ValidationError):
            run_ctx.evaluate_gate_condition(expression, {"metrics": {"hit@5": 1}})


@pytest.mark.parametrize(
    "expression",
    [
        "metrics.unknown@5 >= 0.65",
        "metrics.real_412_hit_at_5 >= 0.65",
        "params.missing >= 1",
        "metrics.hit@5 >=",
        "",
    ],
)
def test_prereg_static_gate_validation_rejects_unknown_or_invalid(expression):
    data = {
        "schema_version": 1,
        "exp_slug": "sft",
        "prereg_version": "v1",
        "title": "t",
        "hypothesis": "h",
        "primary_metric": "hit@5",
        "metrics": [{"name": "hit@5", "direction": "maximize", "aggregation": "mean", "metric_spec_version": "1"}],
        "params": {"model": {"lr": 0.1}},
        "datasets": [],
        "admission": {},
        "gates": [{"id": "g1", "when": expression}],
        "stop_loss": {},
        "row_identity": {},
        "expected_artifacts": [{"path": "predictions.jsonl"}],
        "author_alias": "x",
        "created_at_utc": "2026-01-01T00:00:00Z",
    }
    issues = prereg.validate_prereg_data(data)
    assert any("gates[0]" in issue for issue in issues), issues


def _create_run(env, frozen_path, monkeypatch, kind="official"):

    monkeypatch.setattr(
        run_ctx, "verify_signed_tag",
        lambda root, tag_name, expected_commit=None: {
            "anchor_tag": tag_name, "anchor_commit": expected_commit or "0" * 40,
            "tag_type": "tag", "signature_verified": True,
        },
    )
    created = run_ctx.create_run(env.root, frozen_path, kind=kind)
    output = env.root / created["output_dir"]
    rows = [
        {"id": f"r{i}", "y_true": "pos", "y_pred": "pos" if i % 2 == 0 else "neg", "loss": 0.25}
        for i in range(env.artifact_rows)
    ]
    (output / "predictions.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )
    return created, output


def _finalize_manifest(env, output, run_id, kind, evaluation):
    from exp_contract import guards

    manifest = guards.build_manifest(
        output, run_id=run_id, run_kind=kind, files=["predictions.jsonl"],
        expected_totals={"rows": env.artifact_rows}, evaluation_sha256=evaluation["evaluation_sha256"],
        guard_report_sha256=None, finalized=True,
    )
    guards.atomic_write_json(output / "manifest.json", manifest)


def test_eval_auto_gate_history_and_finish_blocked(tmp_path, helpers, monkeypatch):
    def mutate(data):
        data["metrics"].append({"name": "hit@5", "direction": "maximize", "aggregation": "mean", "metric_spec_version": "1"})
        data["gates"] = [{"id": "hit", "stage": "eval", "when": 'metrics["hit@5"] >= 0.65', "on_fail": "stop"}]

    env = helpers.create_exp_repo(tmp_path, prereg_mutator=mutate)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    created, output = _create_run(env, frozen, monkeypatch)
    run_id = created["run_id"]
    evaluation = run_ctx.run_evaluation(env.root, run_id)
    assert evaluation["gate_evaluation"]["ok"] is False
    _finalize_manifest(env, output, run_id, "official", evaluation)
    with pytest.raises(PreconditionError) as exc:
        run_ctx.finish_run(env.root, run_id, status="succeeded")
    assert exc.value.code == "RUN_STOPPED" and exc.value.exit_code == 2

    rerun = run_ctx.evaluate_and_apply_gates(env.root, run_id, metrics={"hit@5": 1})
    assert rerun["results"][0]["passed"] is True
    assert rerun["ok"] is False and rerun["failed_count"] == 1
    assert json.loads((env.root / created["run_dir"] / "gate_results.json").read_text(encoding="utf-8"))["passed"] is False
    report = run_ctx.verify_run(env.root, run_id, write_report=False, update_ledger=False)
    assert "GATE_FAILED" in report["error_codes"]

    run_dir = env.root / created["run_dir"]
    gate_path = run_dir / "gate_results.json"
    saved = json.loads(gate_path.read_text(encoding="utf-8"))
    saved["passed"] = True
    saved["failed_count"] = 0
    saved["results"] = []
    gate_path.write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(PreconditionError):
        run_ctx.finish_run(env.root, run_id, status="succeeded")
    run_ctx.finish_run(env.root, run_id, status="stopped")


def test_gate_loads_evaluation_and_does_not_wash_stopped_status(tmp_path, helpers, monkeypatch):
    def mutate(data):
        data["gates"] = [{"id": "g1", "when": "metrics.accuracy >= 0.5", "on_fail": "stop"}]

    env = helpers.create_exp_repo(tmp_path, prereg_mutator=mutate)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created, output = _create_run(env, frozen, monkeypatch, "smoke")
    run_id = created["run_id"]
    run_ctx.run_evaluation(env.root, run_id, evaluate_gates=False)
    run_ctx.finish_run(env.root, run_id, status="stopped")
    result = run_ctx.evaluate_and_apply_gates(env.root, run_id, metrics={})
    assert result["ok"] is True
    events = [e for e in run_ctx.load_run_state(env.root, run_id)["events"] if e.get("event_type") == "gate_evaluated"]
    assert events[-1]["status"] == "stopped"


def test_verify_and_promote_require_evaluated_blocking_gates(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    created, output = _create_run(env, frozen, monkeypatch)
    run_id = created["run_id"]
    evaluation = run_ctx.run_evaluation(env.root, run_id, evaluate_gates=False)
    _finalize_manifest(env, output, run_id, "official", evaluation)
    run_ctx.finish_run(env.root, run_id, status="succeeded")
    report = run_ctx.verify_run(env.root, run_id, write_report=False, update_ledger=False)
    assert report["ok"] is False
    assert "GATE_NOT_EVALUATED" in report["error_codes"]
    with pytest.raises(PreconditionError) as exc:
        canonical.promote(env.root, stage="submission", bindings={"entries": [run_id]})
    assert exc.value.code == "PROMOTE_REJECTED_GATE"


def test_promote_audited_stop_waiver_is_recorded(tmp_path, helpers, monkeypatch):
    def mutate(data):
        data["gates"] = [{"id": "g1", "when": "metrics.accuracy >= 2", "on_fail": "stop"}]

    env = helpers.create_exp_repo(tmp_path, prereg_mutator=mutate)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    created, output = _create_run(env, frozen, monkeypatch)
    run_id = created["run_id"]
    evaluation = run_ctx.run_evaluation(env.root, run_id)
    _finalize_manifest(env, output, run_id, "official", evaluation)
    with pytest.raises(PreconditionError) as exc:
        canonical.promote(env.root, stage="submission", bindings={"entries": [run_id]})
    assert exc.value.code == "PROMOTE_REJECTED_GATE"

    waiver = {
        "run_id": run_id, "gate_id": "g1", "reason": "manual review accepted",
        "approved_by": "reviewer", "approved_at_utc": "2026-12-25T00:00:00Z",
    }
    result = canonical.promote(
        env.root, stage="submission", bindings={"entries": [run_id], "gate_waivers": [waiver]}
    )
    assert result["snapshot"]["entries"][0]["gate_waivers"] == [waiver]
    assert result["events"][-1]["gate_waivers"] == [waiver]
    verified = run_ctx.verify_run(
        env.root, run_id, write_report=False, update_ledger=False, gate_waivers=[waiver]
    )
    assert verified["ok"] is True, verified["errors"]
    assert run_ctx.verify_run(env.root, run_id, write_report=False, update_ledger=False)["ok"] is False


def test_corrupt_gate_results_cannot_be_overwritten(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created, _ = _create_run(env, frozen, monkeypatch, "smoke")
    gate_path = env.root / created["run_dir"] / "gate_results.json"
    gate_path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValidationError):
        run_ctx.evaluate_and_apply_gates(env.root, created["run_id"], metrics={"accuracy": 1})
    assert gate_path.read_text(encoding="utf-8") == "{broken"


def test_precheck_rejects_unknown_at_metric_and_cli_gate_loads_evaluation(tmp_path, helpers, monkeypatch, capsys):
    from exp_contract import cli

    def mutate(data):
        data["gates"] = [{"id": "g1", "when": "metrics.unknown@5 >= 0.5"}]

    bad_env = helpers.create_exp_repo(tmp_path / "bad", prereg_mutator=mutate)
    report, _ = prereg.run_precheck(bad_env.root, bad_env.prereg_path)
    assert report["passed"] is False
    assert any("gates[0]" in issue and "unknown@5" in issue for issue in report["issues"])

    env = helpers.create_exp_repo(tmp_path / "good")
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created, _ = _create_run(env, frozen, monkeypatch, "smoke")
    run_ctx.run_evaluation(env.root, created["run_id"], evaluate_gates=False)
    assert cli.main(["--exp-root", str(env.root), "gate", "--run-id", created["run_id"]]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["results"][0]["passed"] is True


def test_smoke_missing_gate_is_warning_but_failure_is_not(tmp_path, helpers, monkeypatch):
    env = helpers.create_exp_repo(tmp_path)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="smoke")
    created, output = _create_run(env, frozen, monkeypatch, "smoke")
    evaluation = run_ctx.run_evaluation(env.root, created["run_id"], evaluate_gates=False)
    _finalize_manifest(env, output, created["run_id"], "smoke", evaluation)
    run_ctx.finish_run(env.root, created["run_id"], status="succeeded")
    report = run_ctx.verify_run(env.root, created["run_id"], write_report=False, update_ledger=False)
    assert report["ok"] is True
    assert report["warnings"] and "GATE_NOT_EVALUATED" not in report["error_codes"]

    failed = run_ctx.evaluate_and_apply_gates(env.root, created["run_id"], metrics={"accuracy": 0})
    assert failed["ok"] is False
    report = run_ctx.verify_run(env.root, created["run_id"], write_report=False, update_ledger=False)
    assert report["ok"] is False and "GATE_FAILED" in report["error_codes"]


def test_void_gate_cannot_be_waived(tmp_path, helpers, monkeypatch):
    def mutate(data):
        data["gates"] = [{"id": "g1", "when": "metrics.accuracy >= 2", "on_fail": "void"}]

    env = helpers.create_exp_repo(tmp_path, prereg_mutator=mutate)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    created, output = _create_run(env, frozen, monkeypatch)
    evaluation = run_ctx.run_evaluation(env.root, created["run_id"])
    assert evaluation["gate_evaluation"]["voided"] is True
    _finalize_manifest(env, output, created["run_id"], "official", evaluation)
    waiver = {
        "run_id": created["run_id"], "gate_id": "g1", "reason": "not allowed",
        "approved_by": "reviewer", "approved_at_utc": "2026-12-25T00:00:00Z",
    }
    with pytest.raises(PreconditionError) as exc:
        canonical.promote(env.root, stage="submission", bindings={"entries": [created["run_id"]], "gate_waivers": [waiver]})
    assert exc.value.code == "PROMOTE_REJECTED_VOIDED"


def test_waiver_cannot_hide_non_gate_stop_loss(tmp_path, helpers, monkeypatch):
    def mutate(data):
        data["gates"] = [{"id": "g1", "when": "metrics.accuracy >= 2", "on_fail": "stop"}]
        data["stop_loss"] = {"max_seconds": -1}

    env = helpers.create_exp_repo(tmp_path, prereg_mutator=mutate)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    created, output = _create_run(env, frozen, monkeypatch)
    run_id = created["run_id"]
    evaluation = run_ctx.run_evaluation(env.root, run_id)
    _finalize_manifest(env, output, run_id, "official", evaluation)
    run_ctx.evaluate_and_apply_gates(env.root, run_id, metrics={"accuracy": 2})
    waiver = {
        "run_id": run_id, "gate_id": "g1", "reason": "only gate is waived",
        "approved_by": "reviewer", "approved_at_utc": "2026-12-25T00:00:00Z",
    }
    with pytest.raises(PreconditionError) as exc:
        canonical.promote(env.root, stage="submission", bindings={"entries": [run_id], "gate_waivers": [waiver]})
    assert exc.value.code == "PROMOTE_REJECTED_STATUS"


def test_parser_strict_brackets_chained_dot_none_and_bool_int_mismatch():
    from exp_contract import gate_expr

    # 缺右方括号与空下标必须严格报错，不得被静默补全
    for bad_expr in ('metrics["a"', "metrics[] >= 1", 'metrics["a".b] >= 1', "metrics. >= 1"):
        with pytest.raises(ValidationError):
            gate_expr.inspect_gate_condition(bad_expr)

    # 下标后接点分属性可正常解析与求值
    assert run_ctx.evaluate_gate_condition(
        'params["model"].lr >= 0.05', {"params": {"model": {"lr": 0.1}}}
    ) is True

    # None 不作为字段引用收集
    assert gate_expr.inspect_gate_condition("metrics.x == None") == [("metrics", "x")]
    assert run_ctx.evaluate_gate_condition("metrics.x == None", {"metrics": {"x": None}}) is True

    # bool 与 int/float 不可跨界相等
    with pytest.raises(ValidationError):
        run_ctx.evaluate_gate_condition("metrics.flag == 1", {"metrics": {"flag": True}})

    # 多 root 全部未命中时保留完整引用路径；真实别名歧义直接上抛
    with pytest.raises(ValidationError) as exc:
        run_ctx.resolve_gate_reference("metrics.missing_field", {"metrics": {"accuracy": 1.0}})
    assert "metrics.missing_field" in str(exc.value)
    with pytest.raises(ValidationError) as amb_exc:
        run_ctx.resolve_gate_reference("metrics.a@1_at_2", {"metrics": {"a@1@2": 1.0, "a_at_1_at_2": 2.0}})
    assert "歧义" in str(amb_exc.value)


def test_precheck_dedup_dotted_metric_bare_root_and_multiple_condition_keys(tmp_path, helpers):
    def mutate_ok(data):
        data["metrics"].append({
            "name": "model.lr", "direction": "minimize", "aggregation": "mean", "metric_spec_version": "1",
        })
        data["gates"] = [{"id": "g_dot", "when": 'metrics["model.lr"] <= 0.5'}]

    ok_env = helpers.create_exp_repo(tmp_path / "dot_ok", prereg_mutator=mutate_ok)
    ok_report, _ = prereg.run_precheck(ok_env.root, ok_env.prereg_path)
    assert ok_report["passed"] is True, ok_report["issues"]

    def mutate_bad(data):
        data["gates"] = [
            {"id": "g_bare", "when": "metrics >= 0.5"},
            {"id": "g_multi", "when": "metrics.accuracy >= 0.5", "expr": "metrics.nonexistent >= 0.5"},
        ]

    bad_env = helpers.create_exp_repo(tmp_path / "bad_multi", prereg_mutator=mutate_bad)
    bad_report, _ = prereg.run_precheck(bad_env.root, bad_env.prereg_path)
    assert bad_report["passed"] is False
    # precheck issues 不重复
    assert len(bad_report["issues"]) == len(set(bad_report["issues"]))
    assert any("gates[0]" in item for item in bad_report["issues"])
    assert any("gates[1]" in item and "nonexistent" in item for item in bad_report["issues"])


def test_empty_stage_gate_and_manual_override_cannot_bypass_evaluation(tmp_path, helpers, monkeypatch):
    def mutate(data):
        data["gates"] = [{"id": "g_empty_stage", "stage": "", "when": "metrics.accuracy >= 0.8", "on_fail": "stop"}]

    env = helpers.create_exp_repo(tmp_path, prereg_mutator=mutate)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    created, output = _create_run(env, frozen, monkeypatch)
    run_id = created["run_id"]

    # 先跳过 eval 自动门禁，手动用假 --metrics 制造一条通过记录
    evaluation = run_ctx.run_evaluation(env.root, run_id, evaluate_gates=False)
    _finalize_manifest(env, output, run_id, "official", evaluation)
    fake_gate = run_ctx.evaluate_and_apply_gates(env.root, run_id, stage="eval", metrics={"accuracy": 0.99})
    assert fake_gate["results"] and fake_gate["results"][0]["gate_id"] == "g_empty_stage"
    assert fake_gate["results"][0]["metrics_source"] == "manual_override"

    # verify_run 与 promote 基于 evaluation.json 真实指标（0.5 < 0.8）必须拦截伪造通过
    report = run_ctx.verify_run(env.root, run_id, write_report=False, update_ledger=False)
    assert report["ok"] is False and "GATE_FAILED" in report["error_codes"]
    with pytest.raises(PreconditionError) as exc:
        canonical.promote(env.root, stage="submission", bindings={"entries": [run_id]})
    assert exc.value.code == "PROMOTE_REJECTED_GATE"


def test_promote_validates_waiver_fields_unknown_runs_and_index_integrity(tmp_path, helpers, monkeypatch):
    def mutate(data):
        data["gates"] = [{"id": "g1", "when": "metrics.accuracy >= 2", "on_fail": "stop"}]

    env = helpers.create_exp_repo(tmp_path, prereg_mutator=mutate)
    frozen, _ = helpers.precheck_and_freeze(env, monkeypatch, level="official")
    created, output = _create_run(env, frozen, monkeypatch)
    run_id = created["run_id"]
    evaluation = run_ctx.run_evaluation(env.root, run_id)
    _finalize_manifest(env, output, run_id, "official", evaluation)

    # 未知 run_id 的豁免必须报错，不得静默忽略
    with pytest.raises(ValidationError):
        canonical.promote(
            env.root,
            stage="submission",
            bindings={
                "entries": [run_id],
                "gate_waivers": [
                    {
                        "run_id": "20261225T000000Z-gpu03-sft-" + "0" * 32,
                        "gate_id": "g1",
                        "reason": "wrong run",
                        "approved_by": "reviewer",
                        "approved_at_utc": "2026-12-25T00:00:00Z",
                    }
                ],
            },
        )

    # 额外未声明字段被白名单剥离
    waiver_with_extra = {
        "run_id": run_id,
        "gate_id": "g1",
        "reason": "audited accept",
        "approved_by": "reviewer",
        "approved_at_utc": "2026-12-25T00:00:00Z",
        "extra_injected": "must-strip",
    }
    promoted = canonical.promote(
        env.root,
        stage="submission",
        bindings={"entries": [run_id], "gate_waivers": [waiver_with_extra]},
    )
    saved_waiver = promoted["snapshot"]["entries"][0]["gate_waivers"][0]
    assert "extra_injected" not in saved_waiver

    # 台账损坏行会被 promote 拒绝（include_index=True）
    index_file = env.root / "runs" / "index.jsonl"
    with index_file.open("a", encoding="utf-8") as stream:
        stream.write("{broken_json_line\n")
    with pytest.raises(PreconditionError) as idx_exc:
        canonical.promote(env.root, stage="revision", bindings={"entries": [run_id]})
    assert idx_exc.value.code == "PROMOTE_REJECTED_VERIFY"





