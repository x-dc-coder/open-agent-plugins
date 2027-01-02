"""Shared atomic UTF-8 file writing for guard-safe callers."""

from __future__ import annotations

import os
import time
from pathlib import Path


def atomic_replace(src: str | Path, dst: str | Path, retries: int = 4) -> None:
    """Replace dst atomically, retrying transient Windows sharing violations."""
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.02 * (attempt + 1))


def atomic_write_text(destination: str | Path, text: str) -> Path:
    import tempfile
    target = Path(destination)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        atomic_replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target
