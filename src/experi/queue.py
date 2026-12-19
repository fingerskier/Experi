"""Atomic JSONL queue management and file locking for Experi."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import tempfile
from typing import Iterator

from experi.models import RunResult, Task


class LockBusyError(RuntimeError):
    """Raised when another Experi run already holds the workspace lock."""


@contextmanager
def workspace_lock(lock_path: Path) -> Iterator[None]:
    """Acquire an exclusive non-blocking flock on lock_path."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockBusyError(
                f"Another Experi run is already active (lock: {lock_path})."
            ) from exc
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _atomic_write_lines(path: Path, lines: list[str]) -> None:
    """Atomically replace path with the provided lines."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(f"{line}\n" for line in lines)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _append_json_line(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"{line}\n")
        handle.flush()
        os.fsync(handle.fileno())


class TaskQueue:
    """Manages instructions.jsonl alongside done.jsonl and failed.jsonl."""

    def __init__(
        self,
        instructions_path: Path,
        done_path: Path | None = None,
        failed_path: Path | None = None,
    ) -> None:
        self.instructions_path = instructions_path
        parent = instructions_path.parent
        self.done_path = done_path or (parent / "done.jsonl")
        self.failed_path = failed_path or (parent / "failed.jsonl")

    def _read_raw_lines(self) -> list[str]:
        if not self.instructions_path.exists():
            return []
        with self.instructions_path.open("r", encoding="utf-8") as handle:
            return [line.rstrip("\r\n") for line in handle]

    def _find_first_task_index(self, raw_lines: list[str]) -> int | None:
        for idx, line in enumerate(raw_lines):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            return idx
        return None

    def list_pending(self) -> list[Task]:
        tasks: list[Task] = []
        for lineno, line in enumerate(self._read_raw_lines(), start=1):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            try:
                tasks.append(Task.from_json_line(stripped))
            except ValueError as exc:
                raise ValueError(
                    f"{self.instructions_path}:{lineno}: {exc}"
                ) from exc
        return tasks

    def peek_first(self) -> Task | None:
        raw_lines = self._read_raw_lines()
        idx = self._find_first_task_index(raw_lines)
        if idx is None:
            return None
        try:
            return Task.from_json_line(raw_lines[idx].strip())
        except ValueError as exc:
            raise ValueError(
                f"{self.instructions_path}:{idx + 1}: {exc}"
            ) from exc

    def append_task(self, task: Task) -> None:
        _append_json_line(self.instructions_path, task.to_dict())

    def replace_first(self, task: Task) -> None:
        """Update the first pending task in place (e.g., to record retry count)."""
        raw_lines = self._read_raw_lines()
        idx = self._find_first_task_index(raw_lines)
        if idx is None:
            raise IndexError("Cannot replace first task in an empty queue.")
        raw_lines[idx] = task.to_json_line()
        _atomic_write_lines(self.instructions_path, raw_lines)

    def pop_first(self) -> None:
        """Remove the first pending task from instructions.jsonl atomically."""
        raw_lines = self._read_raw_lines()
        idx = self._find_first_task_index(raw_lines)
        if idx is None:
            return
        remaining = raw_lines[:idx] + raw_lines[idx + 1 :]
        _atomic_write_lines(self.instructions_path, remaining)

    def record_done(self, result: RunResult) -> None:
        _append_json_line(self.done_path, result.to_audit_dict())

    def record_failed(self, result: RunResult) -> None:
        _append_json_line(self.failed_path, result.to_audit_dict())

    def count_file_entries(self, path: Path) -> int:
        if not path.exists():
            return 0
        count = 0
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    count += 1
        return count
