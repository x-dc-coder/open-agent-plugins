"""Plotting helpers accept all SwanLab formats without requiring plotting deps."""

from __future__ import annotations

import builtins
import datetime
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "swanlab" / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def plot():
    return _load("plot_metrics")


@pytest.fixture
def benchmark(plot):
    sys.modules["plot_metrics"] = plot
    return _load("runs_benchmark")


def _formats():
    sdk = {"keys": ["loss"], "list": [{"key": "loss", "metrics": [
        {"step": 1, "value": 0.8}, {"step": 2, "value": 0.4}]}]}
    return [sdk, {"ok": True, "errmsg": "", "data": sdk}, {"loss": [
        {"step": 1, "value": 0.8}, {"step": 2, "value": 0.4}]}]


@pytest.mark.parametrize("data", _formats())
def test_extract_series_all_formats(plot, data):
    assert plot.extract_series(data, "loss") == ([1.0, 2.0], [0.8, 0.4])
    assert plot.extract_series(data, "missing") == ([], [])


@pytest.mark.parametrize("data", _formats())
def test_benchmark_load_all_formats(benchmark, tmp_path, data):
    path = tmp_path / "metrics.json"
    path.write_text(json.dumps({"name": "exp-a", "path": "u/p/r", "metrics": data}), encoding="utf-8")
    series = benchmark.load_benchmark(str(path), ["loss"])["loss"][0]
    assert series.name == "exp-a" and series.steps == [1.0, 2.0]
    assert series.values == [0.8, 0.4]


def test_stats_running_best_and_step_normalization(plot, benchmark, monkeypatch):
    stats = plot.compute_stats([1.0, 2.0, 3.0])
    assert stats == {"min": 1.0, "max": 3.0, "mean": 2.0, "std": pytest.approx(0.816496580927726), "last": 3.0}
    assert plot.compute_stats([]) == {}
    assert benchmark.running_best([0.2, 0.5, 0.4], "higher") == [0.2, 0.5, 0.5]
    assert benchmark.running_best([0.2, 0.5, 0.4], "lower") == [0.2, 0.2, 0.2]
    assert benchmark.normalize_steps([0, 5, 10]) == [0.0, 50.0, 100.0]
    assert benchmark.normalize_steps([]) == []
    assert benchmark.normalize_steps([0, 0]) == [0.0, 0.0]


@pytest.mark.parametrize("script", ["plot_metrics.py", "runs_benchmark.py"])
def test_help_exits_zero_without_third_party_imports(script):
    proc = subprocess.run([sys.executable, str(SCRIPTS / script), "--help"],
                          text=True, capture_output=True, timeout=20, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "--keys" in proc.stdout and "--json" in proc.stdout


def test_default_output_path(plot, tmp_path, monkeypatch):
    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 23, 19, 52, 41)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plot, "datetime", FixedDateTime)
    assert plot.output_path(None) == tmp_path / "skills-output" / "exp-contract" / "swanlab" / "20261223-195241" / "metrics_chart.png"
    assert plot.output_path(str(tmp_path / "custom.png")) == tmp_path / "custom.png"


def _fake_matplotlib(monkeypatch):
    matplotlib = MagicMock()
    pyplot = MagicMock()
    figure = MagicMock()
    pyplot.subplots.return_value = (figure, MagicMock())
    axis = MagicMock()
    axis.get_legend_handles_labels.return_value = ([], [])
    pyplot.subplots.return_value[1].__getitem__.return_value = axis
    matplotlib.pyplot = pyplot
    monkeypatch.setitem(sys.modules, "matplotlib", matplotlib)
    monkeypatch.setitem(sys.modules, "matplotlib.pyplot", pyplot)
    return figure, pyplot


def test_plot_json_envelope_with_mocked_render(plot, tmp_path, monkeypatch, capsys):
    data = tmp_path / "metrics.json"
    data.write_text(json.dumps(_formats()[1]), encoding="utf-8")
    figure, _ = _fake_matplotlib(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert plot.main(["--data", str(data), "--keys", "loss", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["data"]["keys"] == ["loss"]
    assert payload["data"]["stats"]["loss"]["last"] == 0.4
    assert Path(payload["data"]["output_path"]).name == "metrics_chart.png"
    figure.savefig.assert_called_once()


def test_benchmark_json_envelope_and_default_path(benchmark, tmp_path, monkeypatch, capsys):
    data = tmp_path / "metrics.json"
    data.write_text(json.dumps({"experiments": [{"name": "a", "metrics": _formats()[2]}]}), encoding="utf-8")

    class FixedDateTime(datetime.datetime):
        @classmethod
        def now(cls):
            return cls(2026, 12, 23, 19, 52, 41)

    monkeypatch.setattr(datetime, "datetime", FixedDateTime)
    _fake_matplotlib(monkeypatch)
    monkeypatch.chdir(tmp_path)
    assert benchmark.main(["--data", str(data), "--keys", "loss", "--normalize", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["data"]["stats"]["loss"][0]["last"] == 0.4
    assert Path(payload["data"]["output_path"]).parts[-2:] == ("20261223-195241", "benchmark.png")


@pytest.mark.parametrize("module_name", ["plot", "benchmark"])
def test_missing_matplotlib_is_actionable_exit_two(module_name, request, tmp_path, monkeypatch, capsys):
    module = request.getfixturevalue(module_name)
    data = tmp_path / "metrics.json"
    data.write_text(json.dumps(_formats()[0]), encoding="utf-8")
    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "matplotlib" or name.startswith("matplotlib."):
            raise ImportError("blocked for test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    args = ["--data", str(data), "--keys", "loss", "--json"]
    assert module.main(args) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error"
    assert "uv add matplotlib" in payload["error"]["message"]
