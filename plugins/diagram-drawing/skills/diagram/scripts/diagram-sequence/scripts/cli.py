"""Thin compatibility entrypoint for the unified Core CLI."""

from __future__ import annotations

import sys
from pathlib import Path


def _plugin_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "lib" / "cli.py").is_file():
            return parent
    raise RuntimeError("Cannot locate diagram-drawing plugin root (lib/cli.py)")


_PLUGIN_ROOT = _plugin_root()
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))


def main(argv: list[str] | None = None) -> int:
    from lib.cli import main as core_main

    return core_main(["sequence", *(sys.argv[1:] if argv is None else argv)])


if __name__ == "__main__":
    raise SystemExit(main())
