#!/usr/bin/env python3
"""Plot SwanLab scalar metrics; --help and --data parsing need no third-party imports."""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_NAME = "metrics_chart.png"


def unwrap_envelope(data: Any) -> Any:
    if isinstance(data, dict) and "list" not in data and "keys" not in data and isinstance(data.get("ok"), bool) and "data" in data:
        return data.get("data") or {}
    return data


def extract_series(metric_data: dict[str, Any], key: str) -> tuple[list[float], list[float]]:
    """Accept current SDK, CLI --save envelope, and pre-0.9.0 legacy shapes."""
    data = unwrap_envelope(metric_data)
    if not isinstance(data, dict):
        return [], []
    points: Any = None
    if isinstance(data.get("list"), list):
        for entry in data["list"]:
            if isinstance(entry, dict) and entry.get("key") == key:
                points = entry.get("metrics") or []
                break
    elif key in data:
        entry = data[key]
        points = entry.get("data") if isinstance(entry, dict) and "data" in entry else entry
    steps, values = [], []
    for point in points if isinstance(points, list) else []:
        if not isinstance(point, dict):
            continue
        step = point.get("step", point.get("index"))
        value = point.get("value", point.get("data"))
        if step is None or value is None:
            continue
        try:
            steps.append(float(step))
            values.append(float(value))
        except (TypeError, ValueError):
            continue
    return steps, values


def compute_stats(values: list[float]) -> dict[str, float]:
    """Population statistics with a standard-library fallback when numpy is absent."""
    if not values:
        return {}
    try:
        import numpy as np
        arr = np.array(values)
        return {"min": float(np.min(arr)), "max": float(np.max(arr)), "mean": float(np.mean(arr)), "std": float(np.std(arr)), "last": float(arr[-1])}
    except ImportError:
        mean = sum(values) / len(values)
        return {"min": min(values), "max": max(values), "mean": mean, "std": math.sqrt(sum((v - mean) ** 2 for v in values) / len(values)), "last": values[-1]}


def resolve_api_key(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit
    plugin_root = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(plugin_root / "lib"))
    try:
        from exp_contract.env_profile import SecretProvider
        return SecretProvider().get("SWANLAB_API_KEY")
    except (ImportError, OSError):
        return os.environ.get("SWANLAB_API_KEY")


def fetch_metrics(path: str, keys: list[str], sample: int, api_key: str | None, host: str | None) -> dict[str, Any]:
    try:
        from swanlab.api import Api
    except ImportError as exc:
        raise RuntimeError("SwanLab SDK is required for live queries. Install it in the experiment environment: uv add swanlab") from exc
    api = Api(api_key=api_key, host=host)
    experiment = api.run(path)
    if not experiment.run_id:
        raise ValueError(f"Failed to fetch experiment at path '{path}'. Verify path, host and credentials.")
    return experiment.metrics(keys=keys, sample=sample, ignore_timestamp=True)


def output_path(raw: str | None) -> Path:
    if not raw:
        return Path.cwd() / "skills-output" / "exp-contract" / "swanlab" / datetime.now().strftime("%Y%m%d-%H%M%S") / DEFAULT_NAME
    path = Path(raw).expanduser()
    if path.is_dir() or not path.suffix:
        return path / DEFAULT_NAME
    return path


def render(metric_data: dict[str, Any], keys: list[str], output: Path, title: str | None, dpi: int) -> None:
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise RuntimeError("matplotlib is required to render charts. Install it: uv add matplotlib") from exc
    ncols = min(len(keys), 2)
    nrows = math.ceil(len(keys) / ncols)
    fig, axes = plt.subplots(nrows, ncols, figsize=(7 * ncols, 4.5 * nrows), squeeze=False)
    fig.suptitle(title or "SwanLab Metrics", fontsize=14, fontweight="bold", y=0.98)
    for index, key in enumerate(keys):
        ax = axes[divmod(index, ncols)]
        steps, values = extract_series(metric_data, key)
        if not steps:
            ax.text(0.5, 0.5, "No data", ha="center", va="center", transform=ax.transAxes, color="gray")
        else:
            ax.plot(steps, values, linewidth=1.0, alpha=0.85)
            ax.scatter([steps[-1]], [values[-1]], s=20, zorder=5)
            stats = compute_stats(values)
            text = "  ".join(f"{name}={stats[name]:.6g}" for name in ("min", "max", "mean", "std", "last"))
            ax.text(0.02, 0.02, text, transform=ax.transAxes, fontsize=7, verticalalignment="bottom", bbox=dict(boxstyle="round,pad=0.3", facecolor="lightyellow", alpha=0.8))
            ax.grid(True, alpha=0.3)
        ax.set_title(key, fontsize=11)
        ax.set_xlabel("step")
        ax.set_ylabel(key)
    for index in range(len(keys), nrows * ncols):
        axes[divmod(index, ncols)].set_visible(False)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, dpi=dpi, bbox_inches="tight")
    plt.close(fig)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", nargs="?", help="Experiment path username/project_name/run_id")
    parser.add_argument("--data", help="Pre-fetched SDK, CLI --save, or legacy JSON; skips API calls")
    parser.add_argument("--keys", "-k", required=True, help="Comma-separated metric keys")
    parser.add_argument("--sample", "-s", type=int, default=1500)
    parser.add_argument("--output", "-o", help="Image path or directory; defaults under skills-output/exp-contract/swanlab")
    parser.add_argument("--title", "-t")
    parser.add_argument("--dpi", type=int, default=150)
    parser.add_argument("--api-key", help="Prefer SWANLAB_API_KEY or swanlab login")
    parser.add_argument("--host", help="SwanLab API host for self-hosted instances")
    parser.add_argument("--json", action="store_true", help="Emit one JSON envelope; progress goes to stderr")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    keys = [key.strip() for key in args.keys.split(",") if key.strip()]
    try:
        if not keys:
            raise ValueError("--keys must contain at least one key")
        if not args.path and not args.data:
            raise ValueError("provide either PATH or --data <json_file>")
        if args.sample < 1:
            raise ValueError("--sample must be >= 1")
        if args.data:
            data = json.loads(Path(args.data).read_text(encoding="utf-8-sig"))
            print(f"Loaded metric data: {args.data}", file=sys.stderr)
        else:
            print(f"Fetching metrics: {args.path}", file=sys.stderr)
            data = fetch_metrics(args.path, keys, args.sample, resolve_api_key(args.api_key), args.host)
        target = output_path(args.output)
        render(data, keys, target, args.title or f"Metrics: {args.path or args.data}", args.dpi)
        payload = {"status": "ok", "data": {"output_path": str(target), "keys": keys, "stats": {key: compute_stats(extract_series(data, key)[1]) for key in keys}}}
        print(json.dumps(payload, ensure_ascii=False) if args.json else f"Chart saved to: {target}")
        return 0
    except (OSError, ValueError, RuntimeError, json.JSONDecodeError) as exc:
        payload = {"status": "error", "error": {"code": "PLOT_FAILED", "message": str(exc)}}
        print(json.dumps(payload, ensure_ascii=False) if args.json else f"Error: {exc}",
              file=sys.stdout if args.json else sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
