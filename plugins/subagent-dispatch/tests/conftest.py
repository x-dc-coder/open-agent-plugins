"""In-process runner tests can explicitly isolate host carrier probes."""

from __future__ import annotations

import pytest


@pytest.fixture
def isolate_runner_drift_probe(monkeypatch):
    from lib import runner

    monkeypatch.setattr(
        runner,
        "_drift_check",
        lambda ctx: (None, "unknown", {"mode": "warn", "missing_flags": [], "reasons": ["isolated_test"]}),
    )
