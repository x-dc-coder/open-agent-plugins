from __future__ import annotations

import json
from pathlib import Path

import pytest

from lib.handoff import HandoffError, atomic_write_handoff, load_handoff, validate_handoff


def sample(kind: str) -> dict:
    base = {"schema_version": 1, "kind": kind, "task_id": "task-1", "created_at": "2026-12-19T00:00:00Z"}
    if kind == "review_findings":
        return {**base, "findings": [{"id": "F1", "severity": "high", "description": "缺少校验", "evidence": ["src/a.py:12"]}]}
    if kind == "blue_verdict":
        return {**base, "verdicts": [{"claim_id": "C1", "claim": "存在竞态", "status": "CONFIRMED", "evidence": ["src/a.py:12"], "counter_evidence": ["tests/a.py:3"]}]}
    if kind == "verifier_receipt":
        return {**base, "status": "PASS", "checks": [{"id": "tests", "status": "PASS", "evidence": ["logs/test.log:1"]}], "evidence_paths": ["logs/test.log"], "hallucinations": [], "scope_violations": []}
    return {**base, "verified_facts": [{"fact": "可稳定复现", "reproduction": ["uv run python -m pytest"]}], "eliminated_hypotheses": [{"hypothesis": "网络抖动", "failure_evidence": ["logs/offline.log:2"]}], "unresolved_contradiction": "退出码与结果事件不一致"}


@pytest.mark.parametrize("kind", ["review_findings", "blue_verdict", "verifier_receipt", "failure_handoff_brief"])
def test_valid_schema_contract(kind: str) -> None:
    data = sample(kind)
    assert validate_handoff(data, kind) == data


@pytest.mark.parametrize("kind", ["review_findings", "blue_verdict", "verifier_receipt", "failure_handoff_brief"])
def test_atomic_write_roundtrip(tmp_path: Path, kind: str) -> None:
    data = sample(kind)
    target = tmp_path / ".work" / f"{kind}.json"
    assert atomic_write_handoff(data, target) == target
    assert load_handoff(target) == data
    assert not list(target.parent.glob("*.tmp"))


def test_invalid_schema_preserves_previous_atomic_target(tmp_path: Path) -> None:
    target = tmp_path / ".work" / "review.json"
    atomic_write_handoff(sample("review_findings"), target)
    previous = target.read_bytes()
    data = sample("review_findings")
    data["findings"][0]["severity"] = "URGENT"
    with pytest.raises(HandoffError):
        atomic_write_handoff(data, target)
    assert target.read_bytes() == previous


@pytest.mark.parametrize(
    ("kind", "field_path", "invalid_value", "message"),
    [
        pytest.param(
            "review_findings",
            ("findings", 0, "evidence"),
            ["看起来有问题"],
            "锚点",
            id="review-evidence-without-anchor",
        ),
        pytest.param(
            "blue_verdict",
            ("verdicts", 0, "status"),
            "MAYBE",
            "CONFIRMED",
            id="blue-invalid-status",
        ),
        pytest.param(
            "failure_handoff_brief",
            ("eliminated_hypotheses",),
            None,
            "eliminated_hypotheses",
            id="failure-missing-eliminated-hypotheses",
        ),
    ],
)
def test_invalid_schema_contract_is_rejected(
    kind: str,
    field_path: tuple[str | int, ...],
    invalid_value: object,
    message: str,
) -> None:
    data = sample(kind)
    container = data
    for key in field_path[:-1]:
        container = container[key]
    if invalid_value is None:
        del container[field_path[-1]]
    else:
        container[field_path[-1]] = invalid_value
    with pytest.raises(HandoffError, match=message):
        validate_handoff(data)


@pytest.mark.parametrize("field", ["raw_log", "reasoning_chain", "guess_chain"])
def test_failure_handoff_rejects_unstructured_context(field: str) -> None:
    data = sample("failure_handoff_brief")
    data[field] = "x" * 100
    with pytest.raises(HandoffError, match="禁止"):
        validate_handoff(data)


def test_atomic_write_rejects_destination_outside_work(tmp_path: Path) -> None:
    with pytest.raises(HandoffError, match=".work"):
        atomic_write_handoff(sample("review_findings"), tmp_path / "review.json")


def test_oversized_json_is_rejected(tmp_path: Path) -> None:
    source = tmp_path / "large.json"
    source.write_text(json.dumps(sample("review_findings")) + " " * 1_048_576, encoding="utf-8")
    with pytest.raises(HandoffError, match="大小上限"):
        load_handoff(source)


def test_atomic_write_handoff_retries_transient_permission_error(tmp_path: Path, monkeypatch) -> None:
    import os

    real_replace = os.replace
    calls = {"count": 0}

    def flaky_replace(src, dst):
        calls["count"] += 1
        if calls["count"] == 1:
            raise PermissionError("transient lock")
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky_replace)
    data = sample("review_findings")
    target = tmp_path / ".work" / "retry-review.json"
    assert atomic_write_handoff(data, target) == target
    assert calls["count"] == 2
    assert load_handoff(target) == data
    assert not list(target.parent.glob("*.tmp"))
