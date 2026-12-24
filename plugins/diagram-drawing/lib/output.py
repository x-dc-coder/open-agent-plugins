"""Shared output lifecycle for all diagram helpers.

Final products use ``<cwd>/skills-output/drawing/<timestamp>/<type>/<name>``.
Intermediate products use ``<cwd>/skills-output/drawing/<timestamp>/.work/``.
Explicit output paths always take priority and may live outside the default tree.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional

OUTPUT_ROOT_NAME = "skills-output"
FAMILY_NAME = "drawing"
TIMESTAMP_FMT = "%Y%m%d-%H%M%S"

_RUN_TS: Optional[str] = None


class OutputError(ValueError):
    """Raised when an output location violates the plugin boundary."""


def run_timestamp() -> str:
    """Return one process-wide timestamp so all files of a run share a folder."""
    global _RUN_TS
    if _RUN_TS is None:
        _RUN_TS = datetime.now().strftime(TIMESTAMP_FMT)
    return _RUN_TS


def reset_timestamp() -> None:
    """Reset the cached timestamp (used by tests)."""
    global _RUN_TS
    _RUN_TS = None


def plugin_root() -> Path:
    """Locate the diagram-drawing plugin root from this file."""
    return Path(__file__).resolve().parent.parent


def validate_diagram_type(diagram_type: str) -> str:
    """Reject empty or path-escaping diagram type directories."""
    if not diagram_type or diagram_type in {".", ".."}:
        raise ValueError(f"Invalid diagram type: {diagram_type!r}")
    if "/" in diagram_type or "\\" in diagram_type or "\x00" in diagram_type:
        raise ValueError(f"Diagram type must be a single directory name: {diagram_type!r}")
    return diagram_type


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def ensure_external_to_plugin(target: Path) -> Path:
    """Reject generated files inside the plugin distribution directory."""
    resolved = target.expanduser().resolve()
    root = plugin_root().resolve()
    if _is_within(resolved, root):
        raise OutputError("Diagram outputs must not be written inside the plugin directory.")
    return resolved


def default_output_path(
    diagram_type: str,
    default_name: str,
    cwd: Optional[Path] = None,
    timestamp: Optional[str] = None,
) -> Path:
    """Build the registered final-product path for a diagram type."""
    validate_diagram_type(diagram_type)
    base = (Path(cwd) if cwd is not None else Path.cwd()).resolve()
    ts = timestamp or run_timestamp()
    return ensure_external_to_plugin(
        base / OUTPUT_ROOT_NAME / FAMILY_NAME / ts / diagram_type / default_name
    )


def work_dir(cwd: Optional[Path] = None, timestamp: Optional[str] = None) -> Path:
    """Return the run-specific intermediate-product directory."""
    base = (Path(cwd) if cwd is not None else Path.cwd()).resolve()
    ts = timestamp or run_timestamp()
    return ensure_external_to_plugin(base / OUTPUT_ROOT_NAME / FAMILY_NAME / ts / ".work")


@contextmanager
def work_session(
    cwd: Optional[Path] = None,
    timestamp: Optional[str] = None,
    keep_work: bool = False,
) -> Iterator[Path]:
    """Create ``.work`` and remove it on exit unless ``keep_work`` is set."""
    directory = work_dir(cwd=cwd, timestamp=timestamp)
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield directory
    finally:
        if not keep_work:
            for child in directory.iterdir():
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink(missing_ok=True)
            directory.rmdir()


def _atomic_write(target: Path, data: bytes) -> Path:
    destination = ensure_external_to_plugin(Path(target))
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix=f".{destination.name}.",
            suffix=".tmp",
            dir=destination.parent,
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, destination)
        temporary = None
        return destination
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def atomic_write_bytes(target: Path, data: bytes) -> Path:
    """Atomically replace a file and clean the temporary file on failure."""
    return _atomic_write(Path(target), data)


def atomic_write_text(target: Path, text: str) -> Path:
    """Atomically write UTF-8 text using the same transaction as bytes."""
    return _atomic_write(Path(target), text.encode("utf-8"))


@dataclass
class OutputPlan:
    """Resolved output locations for one CLI run."""

    primary: Path
    companion: Optional[Path] = None

    def commit(self) -> Path:
        """Return the primary output path after the caller writes the file."""
        return self.primary


def plan_output(
    diagram_type: str,
    default_name: str,
    explicit: Optional[str] = None,
    cwd: Optional[Path] = None,
    timestamp: Optional[str] = None,
    companion_name: Optional[str] = None,
) -> OutputPlan:
    """Resolve an explicit output or the registered final-product tree."""
    if explicit:
        candidate = Path(explicit).expanduser()
        if not candidate.is_absolute() and cwd is not None:
            candidate = Path(cwd).expanduser() / candidate
        primary = candidate if candidate.suffix else candidate / default_name
        primary = ensure_external_to_plugin(primary)
        companion = primary.with_name(f"{primary.stem}.mmd") if companion_name else None
        if companion is not None:
            companion = ensure_external_to_plugin(companion)
        return OutputPlan(primary=primary, companion=companion)

    primary = default_output_path(diagram_type, default_name, cwd=cwd, timestamp=timestamp)
    companion = (
        primary.with_name(companion_name)
        if companion_name
        else None
    )
    if companion is not None:
        companion = ensure_external_to_plugin(companion)
    return OutputPlan(primary=primary, companion=companion)
