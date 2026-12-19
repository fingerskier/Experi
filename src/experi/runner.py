"""Single-run orchestration and logging for Experi."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import shlex
from typing import Callable

from experi.backends import build_cli_command, execute_task
from experi.models import RunResult, Task
from experi.queue import TaskQueue, workspace_lock

ExecutorFn = Callable[[Task, str, Path], RunResult]


def _write_run_log(logs_dir: Path, result: RunResult, cwd: Path) -> Path:
    logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe_id = "".join(
        ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in result.task.id
    )
    log_path = logs_dir / f"{stamp}_{safe_id}.log"

    cmd_display = " ".join(shlex.quote(arg) for arg in result.command)
    sections = [
        f"task_id: {result.task.id}",
        f"topic: {result.task.topic or ''}",
        f"backend: {result.backend}",
        f"mode: {result.task.mode}",
        f"model: {result.task.model or '(default)'}",
        f"cwd: {cwd}",
        f"started_at: {result.started_at}",
        f"finished_at: {result.finished_at}",
        f"duration_s: {result.duration_s:.3f}",
        f"exit_code: {result.exit_code}",
        f"timed_out: {result.timed_out}",
        f"command: {cmd_display}",
    ]
    if result.error:
        sections.append(f"error: {result.error}")

    body = (
        "\n".join(sections)
        + "\n\n--- STDOUT ---\n"
        + (result.stdout or "")
        + "\n--- STDERR ---\n"
        + (result.stderr or "")
        + "\n"
    )
    log_path.write_text(body, encoding="utf-8")
    return log_path


def run_next(
    instructions_path: Path,
    workspace_dir: Path,
    logs_dir: Path | None = None,
    lock_path: Path | None = None,
    dry_run: bool = False,
    executor: ExecutorFn = execute_task,
) -> tuple[Task | None, RunResult | None, list[str] | None]:
    """Process the first pending task in instructions_path.

    Returns (task, result, planned_command):
      - (None, None, None) when the queue is empty.
      - (task, None, planned_command) when dry_run is True.
      - (task, result, result.command) after executing the task.
    """
    queue = TaskQueue(instructions_path)
    resolved_lock = lock_path or (instructions_path.parent / ".experi.lock")
    resolved_logs = logs_dir or (instructions_path.parent / "logs")

    with workspace_lock(resolved_lock):
        task = queue.peek_first()
        if task is None:
            return None, None, None

        prompt = task.build_prompt()
        target_cwd = task.resolve_cwd(workspace_dir)
        planned_cmd = (
            build_cli_command(task, prompt)
            if task.mode == "cli"
            else [f"sdk:{task.resolved_backend}"]
        )

        if dry_run:
            return task, None, planned_cmd

        result = executor(task, prompt, target_cwd)
        result.log_file = _write_run_log(resolved_logs, result, target_cwd)

        if result.ok:
            result.disposition = "done"
            queue.pop_first()
            queue.record_done(result)
        elif task.retries < task.max_retries:
            task.retries += 1
            result.disposition = "retrying"
            queue.replace_first(task)
        else:
            result.disposition = "failed"
            queue.pop_first()
            queue.record_failed(result)

        return task, result, result.command
