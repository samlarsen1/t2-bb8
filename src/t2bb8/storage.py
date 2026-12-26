"""Atomic file writer, so a failed or interrupted run never leaves a half-written data file."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def to_json(data: Any) -> str:
    """Format ``data`` as pretty-printed JSON with a trailing newline.

    Args:
        data: JSON-serialisable data.

    Returns:
        The JSON text.
    """
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def write_files(directory: Path, contents: Mapping[str, str]) -> None:
    """Write a set of UTF-8 files, replacing existing ones only once all are fully written.

    Every file is first written to a temp file in ``directory``. If any of those writes fails,
    the existing files are untouched. The files are then replaced one by one, each atomically,
    in the order given.

    Args:
        directory: Destination directory; created if missing.
        contents: File contents by file name.

    Raises:
        OSError: If a file can't be written or replaced.
    """
    directory.mkdir(parents=True, exist_ok=True)
    staged: list[tuple[Path, Path]] = []
    try:
        for name, text in contents.items():
            fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=f".{name}.", suffix=".tmp")
            staged.append((Path(tmp_name), directory / name))
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
        for tmp, path in staged:
            os.replace(tmp, path)
    except BaseException:
        for tmp, _ in staged:
            tmp.unlink(missing_ok=True)
        raise
