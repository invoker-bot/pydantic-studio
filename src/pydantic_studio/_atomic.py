"""Shared same-directory atomic file writes."""

from __future__ import annotations

import os
import stat
import tempfile
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, overload

if TYPE_CHECKING:
    from collections.abc import Iterator
    from contextlib import AbstractContextManager
    from typing import BinaryIO, Literal, TextIO


@overload
def atomic_open(
    path: Path,
    *,
    prefix: str,
    mode: Literal["w"],
    encoding: str | None = None,
) -> AbstractContextManager[TextIO]: ...


@overload
def atomic_open(
    path: Path,
    *,
    prefix: str,
    mode: Literal["wb"],
    encoding: str | None = None,
) -> AbstractContextManager[BinaryIO]: ...


@contextmanager
def atomic_open(
    path: Path,
    *,
    prefix: str,
    mode: Literal["w", "wb"],
    encoding: str | None = None,
) -> Iterator[TextIO | BinaryIO]:
    """Yield a temp file and atomically replace ``path`` when writing succeeds.

    Existing targets retain their permission mode. New targets are explicitly
    owner-readable and owner-writable. The temporary file stays private until
    its handle closes, and failures leave the target unchanged.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        existing_mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        existing_mode = None

    fd, tmp_name = tempfile.mkstemp(prefix=prefix, dir=str(path.parent))
    tmp_path = Path(tmp_name)
    handle: TextIO | BinaryIO | None = None
    try:
        try:
            handle = (
                os.fdopen(fd, mode)
                if mode == "wb"
                else os.fdopen(fd, mode, encoding=encoding or "utf-8")
            )
        except BaseException:
            with suppress(OSError):
                os.close(fd)
            fd = -1
            raise
        fd = -1

        try:
            yield handle
        finally:
            handle.close()

        os.chmod(tmp_path, existing_mode if existing_mode is not None else 0o600)
        os.replace(tmp_path, path)
    except BaseException:
        if fd >= 0:
            with suppress(OSError):
                os.close(fd)
        elif handle is not None and not handle.closed:
            with suppress(OSError):
                handle.close()
        with suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise
