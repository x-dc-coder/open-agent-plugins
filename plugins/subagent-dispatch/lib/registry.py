"""Business-layer aggregation of carrier drivers and declarative baselines."""

from __future__ import annotations

from typing import Any, Callable

from lib import baselines, drivers


def _checked() -> dict[str, Any]:
    data = baselines.load_baselines()
    expected = set(data["carriers"])
    if set(drivers.DRIVERS) != expected:
        raise drivers.DriverError(f"载体注册表与基线不一致: drivers={sorted(drivers.DRIVERS)} baselines={sorted(expected)}")
    return data


def carrier_names() -> list[str]:
    return sorted(_checked()["carriers"])


def carrier_error_text(label: str) -> str:
    return f"{label} 必须是 {'/'.join(carrier_names())}"


def driver_for(carrier: str) -> drivers.CarrierDriver:
    return drivers.get_driver(carrier)


def resolve_binary(carrier: str, which: Callable[[str], str | None]) -> str | None:
    baseline = baselines.baseline_for(_checked(), carrier)
    for name in [baseline["binary"], *baseline.get("aliases", [])]:
        resolved = which(name)
        if resolved:
            return resolved
    return None


def all_drivers() -> dict[str, drivers.CarrierDriver]:
    _checked()
    return dict(drivers.DRIVERS)
