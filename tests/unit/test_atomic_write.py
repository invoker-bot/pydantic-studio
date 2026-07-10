from __future__ import annotations

import errno
import os
import stat
from contextlib import suppress
from pathlib import Path

import pytest

import pydantic_studio._atomic as atomic_module
from pydantic_studio._atomic import atomic_open


def _temporary_files(directory: Path, prefix: str) -> list[Path]:
    return [path for path in directory.iterdir() if path.name.startswith(prefix)]


def test_atomic_open_preserves_existing_mode(tmp_path: Path) -> None:
    target = tmp_path / "config.json"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o640)

    with atomic_open(target, prefix=".tmp-test-", mode="w", encoding="utf-8") as handle:
        handle.write("new")

    assert target.read_text(encoding="utf-8") == "new"
    assert stat.S_IMODE(target.stat().st_mode) == 0o640


def test_atomic_open_uses_owner_only_mode_for_new_file(tmp_path: Path) -> None:
    target = tmp_path / "new.json"

    with atomic_open(target, prefix=".tmp-test-", mode="w", encoding="utf-8") as handle:
        handle.write("new")

    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_atomic_open_writes_binary_payload(tmp_path: Path) -> None:
    target = tmp_path / "draft.bin"

    with atomic_open(target, prefix=".tmp-binary-", mode="wb") as handle:
        handle.write(b"\x00draft\xff")

    assert target.read_bytes() == b"\x00draft\xff"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_atomic_open_keeps_target_and_cleans_temp_when_body_raises(tmp_path: Path) -> None:
    class BodyFailure(BaseException):
        pass

    prefix = ".tmp-body-"
    target = tmp_path / "config.json"
    target.write_text("old", encoding="utf-8")
    handle = None

    def write_then_fail() -> None:
        nonlocal handle
        with atomic_open(target, prefix=prefix, mode="w", encoding="utf-8") as opened:
            handle = opened
            opened.write("new")
            raise BodyFailure

    with pytest.raises(BodyFailure):
        write_then_fail()

    assert handle is not None
    assert handle.closed
    assert target.read_text(encoding="utf-8") == "old"
    assert _temporary_files(tmp_path, prefix) == []


def test_atomic_open_keeps_target_and_cleans_temp_when_replace_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class ReplaceFailure(BaseException):
        pass

    prefix = ".tmp-replace-"
    target = tmp_path / "config.json"
    target.write_text("old", encoding="utf-8")
    handle = None

    def fail_replace(source: str | Path, destination: str | Path) -> None:
        assert Path(source).parent == target.parent
        assert Path(destination) == target
        raise ReplaceFailure

    def write() -> None:
        nonlocal handle
        with atomic_open(target, prefix=prefix, mode="w", encoding="utf-8") as opened:
            handle = opened
            opened.write("new")

    monkeypatch.setattr(atomic_module.os, "replace", fail_replace)

    with pytest.raises(ReplaceFailure):
        write()

    assert handle is not None
    assert handle.closed
    assert target.read_text(encoding="utf-8") == "old"
    assert _temporary_files(tmp_path, prefix) == []


def test_atomic_open_closes_fd_and_cleans_temp_when_fdopen_raises(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FdopenFailure(BaseException):
        pass

    prefix = ".tmp-fdopen-"
    target = tmp_path / "config.json"
    target.write_text("old", encoding="utf-8")
    opened_fd: int | None = None

    def fail_fdopen(fd: int, *_args: object, **_kwargs: object) -> None:
        nonlocal opened_fd
        opened_fd = fd
        raise FdopenFailure

    def enter_atomic_open() -> None:
        with atomic_open(target, prefix=prefix, mode="w", encoding="utf-8"):
            pytest.fail("body must not run when fdopen fails")

    monkeypatch.setattr(atomic_module.os, "fdopen", fail_fdopen)

    with pytest.raises(FdopenFailure):
        enter_atomic_open()

    assert opened_fd is not None
    with pytest.raises(OSError, match="Bad file descriptor") as error:
        os.fstat(opened_fd)
    assert error.value.errno == errno.EBADF
    assert target.read_text(encoding="utf-8") == "old"
    assert _temporary_files(tmp_path, prefix) == []


def test_atomic_open_closes_raw_fd_and_cleans_temp_when_handle_close_persists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class CloseFailure(BaseException):
        pass

    class PersistentCloseFailureHandle:
        def __init__(self, fd: int) -> None:
            self.fd = fd
            self.close_calls = 0

        @property
        def closed(self) -> bool:
            return False

        def write(self, payload: str) -> int:
            return os.write(self.fd, payload.encode("utf-8"))

        def close(self) -> None:
            self.close_calls += 1
            raise primary_failure if self.close_calls == 1 else secondary_failure

    prefix = ".tmp-close-"
    target = tmp_path / "config.json"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o640)
    primary_failure = CloseFailure("primary close failure")
    secondary_failure = CloseFailure("secondary close failure")
    opened_fd: int | None = None
    failing_handle: PersistentCloseFailureHandle | None = None

    def fail_close_fdopen(fd: int, *_args: object, **_kwargs: object) -> object:
        nonlocal failing_handle, opened_fd
        opened_fd = fd
        failing_handle = PersistentCloseFailureHandle(fd)
        return failing_handle

    def write() -> None:
        with atomic_open(target, prefix=prefix, mode="w", encoding="utf-8") as handle:
            handle.write("new")

    monkeypatch.setattr(atomic_module.os, "fdopen", fail_close_fdopen)

    try:
        with pytest.raises(CloseFailure) as error:
            write()

        assert opened_fd is not None
        assert failing_handle is not None
        try:
            os.fstat(opened_fd)
        except OSError as fd_error:
            fd_is_closed = fd_error.errno == errno.EBADF
        else:
            fd_is_closed = False
        leftovers = _temporary_files(tmp_path, prefix)
        assert (
            error.value is primary_failure,
            failing_handle.close_calls,
            fd_is_closed,
            target.read_text(encoding="utf-8"),
            stat.S_IMODE(target.stat().st_mode),
            leftovers,
        ) == (True, 1, True, "old", 0o640, [])
    finally:
        if opened_fd is not None:
            with suppress(OSError):
                os.close(opened_fd)
        for leftover in _temporary_files(tmp_path, prefix):
            leftover.unlink(missing_ok=True)
