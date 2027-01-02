from __future__ import annotations

import json

import pytest

from lib.versions import classify_drift, detect_snapshot_drift, in_range, parse_version, read_snapshot, write_snapshot


@pytest.mark.parametrize("version,spec,expected", [
    ("v24.22.1", "^24.22.1", True), ("24.22.0", "^24.22.1", False),
    ("26.12.1", "^24.22.1 || ^26.12.1", True), ("22.12.0", "^24.22.1 || ^26.12.1", False),
    ("0.2.9", "0.2.x", True), ("0.3.0", "0.2.x", False),
    ("1.5.0", ">=1.2.0 <2.0.0", True), ("bad", "^1.0.0", False),
    ("0.0.3", "^0.0.3", True), ("0.0.4", "^0.0.3", False),
    ("0.2.9", "^0.2.1", True), ("0.3.0", "^0.2.1", False),
    ("1.5.0", "invalid || ^1.2.0", True), ("2.0.0", "invalid || ^1.2.0", False),
    ("1.2.3", "1.2.x", True), ("1.3.0", "1.2.x", False),
])
def test_ranges(version, spec, expected) -> None:
    assert bool(in_range(parse_version(version), spec)) is expected


def test_classify_drift_help_failure_is_fail_open() -> None:
    baseline = {"tested_range": "^1.0.0", "required_flags": ["--model"]}
    assert classify_drift("1.0.1", baseline, None)[0] == "unverified"
    assert classify_drift("2.0.0", baseline, None)[0] == "incompatible"
    assert classify_drift("1.0.1", baseline, [])[0] == "incompatible"
    assert classify_drift("", baseline, None)[0] == "unknown"


def test_snapshot_round_trip_and_path_drift(tmp_path) -> None:
    binary = tmp_path / "carrier.exe"
    binary.write_bytes(b"abc")
    path = tmp_path / "snapshot.json"
    data = {"carriers": {"grok": {"path": str(binary), "mtime_ns": binary.stat().st_mtime_ns, "size": 3, "drift_status": "in_baseline"}}}
    write_snapshot(path, data)
    assert read_snapshot(path) == data
    assert detect_snapshot_drift(data, {}) == []
    binary.write_bytes(b"abcd")
    assert detect_snapshot_drift(data, {})[0]["reason"] == "binary_changed"
    binary.unlink()
    assert detect_snapshot_drift(data, {})[0]["reason"] == "path_missing"


def test_snapshot_drift_checks_recorded_version_against_baseline(tmp_path) -> None:
    binary = tmp_path / "carrier"
    binary.write_bytes(b"abc")
    data = {"carriers": {"grok": {"path": str(binary), "size": 3, "mtime_ns": binary.stat().st_mtime_ns,
                                  "version": "grok 9.0.0", "drift_status": "in_baseline"}}}
    baselines = {"carriers": {"grok": {"tested_range": "^1.0.0"}}}
    assert detect_snapshot_drift(data, baselines)[0]["reason"] == "outside_tested_range"

