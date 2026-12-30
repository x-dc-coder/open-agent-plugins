#!/usr/bin/env python3
"""Compare the same SwanLab metric across experiments with running-best envelopes."""
from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plot_metrics import compute_stats, extract_series, output_path, resolve_api_key

DEFAULT_NAME = "benchmark.png"
COLORS = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b", "#e377c2", "#7f7f7f", "#bcbd22", "#17becf"]


@dataclass
class ExperimentSeries:
    name: str
    path: str
    steps: list[float]
    values: list[float]


def running_best(values: list[float], direction: str) -> list[float]:
    best = float("-inf") if direction == "higher" else float("inf")
    result = []
    for value in values:
        best = max(best, value) if direction == "higher" else min(best, value)
        result.append(best)
    return result


def normalize_steps(steps: list[float]) -> list[float]:
    if not steps:
        return []
    total = max(steps) or 1
    return [step / total * 100.0 for step in steps]


def load_benchmark(path: str, keys: list[str]) -> dict[str, list[ExperimentSeries]]:
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    experiments = raw if isinstance(raw, list) else raw.get("experiments", [raw])
    result: dict[str, list[ExperimentSeries]] = {key: [] for key in keys}
    for experiment in experiments:
        if not isinstance(experiment, dict):
            continue
        name = str(experiment.get("name") or "unknown")
        exp_path = str(experiment.get("path") or "")
        metrics = experiment.get("metrics", experiment)
        for key in keys:
            steps, values = extract_series(metrics, key)
            result[key].append(ExperimentSeries(name, exp_path, steps, values))
    return result


def fetch_benchmark(paths: list[str], keys: list[str], sample: int, api_key: str | None, host: str | None, labels: list[str] | None) -> dict[str, list[ExperimentSeries]]:
    try:
        from swanlab.api import Api
    except ImportError as exc:
        raise RuntimeError("SwanLab SDK is required for live queries. Install it in the experiment environment: uv add swanlab") from exc
    api = Api(api_key=api_key, host=host)
    result: dict[str, list[ExperimentSeries]] = {key: [] for key in keys}
    for index, path in enumerate(paths):
        experiment = api.run(path)
        if not experiment.run_id:
            raise ValueError(f"Failed to fetch experiment at path '{path}'. Verify path, host and credentials.")
        name = labels[index] if labels else experiment.name
        raw = experiment.metrics(keys=keys, sample=sample, ignore_timestamp=True)
        for key in keys:
            steps, values = extract_series(raw, key)
            result[key].append(ExperimentSeries(name, path, steps, values))
    return result


def render(all_series: dict[str, list[ExperimentSeries]], keys: list[str], output: Path, title: str | None, direction: str, normalize: bool, dpi: int) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise RuntimeError("matplotlib is required to render charts. Install it: uv add matplotlib") from exc
    ncols = min(len(keys), 2)
    nrows = math.ceil(len(keys) / ncols)
    fig, axes = plt.subplots(nrows, ncols, figsize=(9 * ncols, 5.5 * nrows), squeeze=False)
    fig.suptitle(title or "Cross-Experiment Benchmark", fontsize=14, fontweight="bold", y=0.98)
    for key_index, key in enumerate(keys):
        ax = axes[divmod(key_index, ncols)]
        series_list = all_series[key]
        for index, series in enumerate(series_list):
            if not series.steps:
                continue
            x = normalize_steps(series.steps) if normalize else series.steps
            color = COLORS[index % len(COLORS)]
            ax.plot(x, series.values, linewidth=1.0, alpha=0.6, color=color, label=series.name)
            ax.step(x, running_best(series.values, direction), where="post", linewidth=2.2, alpha=0.85, color=color, linestyle="--", label=f"{series.name} (best)")
            ax.scatter([x[-1]], [series.values[-1]], s=24, color=color, zorder=5, edgecolors="white", linewidths=0.6)
        if not any(series.values for series in series_list):
            ax.text(0.5, 0.5, "No data", ha="center", va="center", transform=ax.transAxes, color="gray")
        else:
            handles, labels = ax.get_legend_handles_labels()
            unique, seen, best_proxy = [], set(), None
            for handle, label in zip(handles, labels):
                if label.endswith(" (best)"):
                    best_proxy = best_proxy or handle
                elif label not in seen:
                    seen.add(label)
                    unique.append((handle, label))
            if best_proxy is not None:
                unique.append((best_proxy, "running best (--)"))
            ax.legend([item[0] for item in unique], [item[1] for item in unique], loc="best", fontsize=8)
            lines = []
            for series in series_list:
                stats = compute_stats(series.values)
                if stats:
                    lines.append(f"{series.name}: last={stats['last']:.4g} mean={stats['mean']:.4g}")
            if lines:
                ax.text(0.02, 0.02, "\n".join(lines), transform=ax.transAxes, fontsize=7, verticalalignment="bottom", fontfamily="monospace", bbox=dict(boxstyle="round,pad=0.3", facecolor="lightyellow", alpha=0.8))
        ax.set_title(key, fontsize=12)
        ax.set_xlabel("progress (%)" if normalize else "step")
        ax.set_ylabel(key)
        ax.grid(True, alpha=0.3)
    for index in range(len(keys), nrows * ncols):
        axes[divmod(index, ncols)].set_visible(False)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=dpi, bbox_inches="tight")
    import matplotlib.pyplot as plt
    plt.close(fig)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="*", help="Experiment paths username/project/run_id")
    parser.add_argument("--keys", "-k", required=True)
    parser.add_argument("--labels", help="Comma-separated labels matched to paths by order")
    parser.add_argument("--sample", "-s", type=int, default=1500)
    parser.add_argument("--direction", choices=["higher", "lower"], default="higher")
    parser.add_argument("--normalize", action="store_true", help="Normalize progress to 0-100%%")
    parser.add_argument("--output", "-o", help="Image path or directory; defaults under skills-output/exp-contract/swanlab")
    parser.add_argument("--title", "-t")
    parser.add_argument("--dpi", type=int, default=150)
    parser.add_argument("--api-key", help="Prefer SWANLAB_API_KEY or swanlab login")
    parser.add_argument("--data", help="Pre-fetched benchmark JSON; skips API calls")
    parser.add_argument("--host", help="SwanLab API host for self-hosted instances")
    parser.add_argument("--json", action="store_true", help="Emit one JSON envelope; progress goes to stderr")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    keys = [key.strip() for key in args.keys.split(",") if key.strip()]
    try:
        if not keys:
            raise ValueError("--keys must contain at least one key")
        if not args.paths and not args.data:
            raise ValueError("provide PATH arguments or --data <json_file>")
        if args.sample < 1:
            raise ValueError("--sample must be >= 1")
        labels = [label.strip() for label in args.labels.split(",")] if args.labels else None
        if labels and len(labels) != len(args.paths):
            raise ValueError(f"--labels has {len(labels)} items but {len(args.paths)} paths given")
        if args.data:
            all_series = load_benchmark(args.data, keys)
            print(f"Loaded benchmark data: {args.data}", file=sys.stderr)
        else:
            print(f"Fetching {len(args.paths)} experiments", file=sys.stderr)
            all_series = fetch_benchmark(args.paths, keys, args.sample, resolve_api_key(args.api_key), args.host, labels)
        target = output_path(args.output) if args.output else Path.cwd() / "skills-output" / "exp-contract" / "swanlab" / __import__("datetime").datetime.now().strftime("%Y%m%d-%H%M%S") / DEFAULT_NAME
        render(all_series, keys, target, args.title, args.direction, args.normalize, args.dpi)
        stats = {key: [{"name": series.name, **compute_stats(series.values)} for series in all_series[key]] for key in keys}
        payload = {"status": "ok", "data": {"output_path": str(target), "keys": keys, "stats": stats}}
        print(json.dumps(payload, ensure_ascii=False) if args.json else f"Chart saved to: {target}")
        return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        payload = {"status": "error", "error": {"code": "BENCHMARK_FAILED", "message": str(exc)}}
        print(json.dumps(payload, ensure_ascii=False) if args.json else f"Error: {exc}",
              file=sys.stdout if args.json else sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
