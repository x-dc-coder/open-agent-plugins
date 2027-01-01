"""Shared stdlib-only filesystem helpers safe for guard hot paths."""

from __future__ import annotations

import os
import time
from pathlib import Path


def atomic_replace(src: str | Path, dst: str | Path, retries: int = 4) -> None:
    """Replace dst with src atomically, retrying transient Windows PermissionError."""
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.02 * (attempt + 1))
