"""Command-line interface for Experi."""

from __future__ import annotations

import argparse
from pathlib import Path
import shlex
import sys

from experi import __version__
from experi.models import (
    VALID_BACKENDS,
    VALID_EFFORTS,
    VALID_MODES,
    VALID_OUTPUT_FORMATS,
    Task,
)
from experi.queue import LockBusyError, TaskQueue
from experi.runner import run_next

DEFAULT_AGENTS_TEMPLATE = """# AGENTS.md

## Research Conventions
- Keep notes concise, well-sourced, and organized under `research/`.
- Update existing topic files in place when refreshing research rather than duplicating them.
- Include a short "Last Updated" date and key takeaways at the top of each research note.
"""


def _add_common_queue_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-f",
        "--file",
        dest="instructions_file",
        default="instructions.jsonl",
        help="Path to the JSONL instructions queue (default: instructions.jsonl).",
    )


def _cmd_run(args: argparse.Namespace) -> int:
    workspace_dir = Path(args.cwd).resolve()
    instructions_path = Path(args.instructions_file)
    if not instructions_path.is_absolute():
        instructions_path = workspace_dir / instructions_path

    logs_dir = Path(args.logs_dir) if args.logs_dir else None
    if logs_dir and not logs_dir.is_absolute():
        logs_dir = workspace_dir / logs_dir

    lock_path = Path(args.lock_file) if args.lock_file else None
    if lock_path and not lock_path.is_absolute():
        lock_path = workspace_dir / lock_path

    try:
        task, result, planned_cmd = run_next(
            instructions_path=instructions_path,
            workspace_dir=workspace_dir,
            logs_dir=logs_dir,
            lock_path=lock_path,
            dry_run=args.dry_run,
        )
    except LockBusyError as exc:
        print(str(exc), file=sys.stderr)
        return 0
    except ValueError as exc:
        print(f"Error reading queue: {exc}", file=sys.stderr)
        return 2

    if task is None:
        print("Queue is empty; nothing to run.")
        return 0

    if args.dry_run:
        cmd_str = " ".join(shlex.quote(part) for part in (planned_cmd or []))
        print(f"[dry-run] task={task.id} backend={task.resolved_backend} mode={task.mode}")
        print(f"[dry-run] topic={task.topic or '(custom prompt)'}")
        print(f"[dry-run] cwd={task.resolve_cwd(workspace_dir)}")
        print(f"[dry-run] command={cmd_str}")
        return 0

    assert result is not None
    if result.ok:
        print(
            f"Completed task {task.id} ({result.backend}) in {result.duration_s:.1f}s. "
            f"Log: {result.log_file}"
        )
        return 0

    status_note = (
        f"will retry ({task.retries}/{task.max_retries})"
        if result.disposition == "retrying"
        else "moved to failed.jsonl"
    )
    print(
        f"Task {task.id} failed (exit={result.exit_code}, {status_note}). "
        f"Log: {result.log_file}",
        file=sys.stderr,
    )
    if result.error:
        print(f"Reason: {result.error}", file=sys.stderr)
    return result.exit_code or 1


def _cmd_add(args: argparse.Namespace) -> int:
    workspace_dir = Path(args.cwd).resolve()
    instructions_path = Path(args.instructions_file)
    if not instructions_path.is_absolute():
        instructions_path = workspace_dir / instructions_path

    try:
        task = Task(
            topic=args.topic,
            prompt=args.prompt,
            model=args.model,
            mode=args.mode,
            backend=args.backend,
            effort=args.effort,
            cwd=args.task_cwd,
            timeout=args.timeout,
            sandbox=not args.no_sandbox,
            skip_permissions=args.skip_permissions,
            output_format=args.output_format,
            max_retries=args.max_retries,
        )
    except ValueError as exc:
        print(f"Invalid task: {exc}", file=sys.stderr)
        return 2

    queue = TaskQueue(instructions_path)
    queue.append_task(task)
    print(
        f"Queued task {task.id} -> {instructions_path} "
        f"(backend={task.resolved_backend}, mode={task.mode})"
    )
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    workspace_dir = Path(args.cwd).resolve()
    instructions_path = Path(args.instructions_file)
    if not instructions_path.is_absolute():
        instructions_path = workspace_dir / instructions_path

    queue = TaskQueue(instructions_path)
    try:
        pending = queue.list_pending()
    except ValueError as exc:
        print(f"Error reading queue: {exc}", file=sys.stderr)
        return 2

    done_count = queue.count_file_entries(queue.done_path)
    failed_count = queue.count_file_entries(queue.failed_path)

    print(
        f"Pending: {len(pending)} | Done: {done_count} | Failed: {failed_count} "
        f"({instructions_path})"
    )
    for idx, task in enumerate(pending, start=1):
        label = task.topic or (task.prompt or "")[:60]
        model_str = task.model or "default"
        retry_str = f" retries={task.retries}/{task.max_retries}" if task.max_retries else ""
        print(
            f"  {idx}. [{task.id}] ({task.resolved_backend}/{task.mode} model={model_str}{retry_str}) {label}"
        )
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    workspace_dir = Path(args.cwd).resolve()
    instructions_path = workspace_dir / args.instructions_file
    agents_path = workspace_dir / "AGENTS.md"

    created: list[Path] = []
    if not instructions_path.exists():
        sample = Task(
            topic="Example research topic: review workspace structure and summarize goals",
            backend="agy",
            mode="cli",
        )
        instructions_path.write_text(f"{sample.to_json_line()}\n", encoding="utf-8")
        created.append(instructions_path)

    if args.with_agents and not agents_path.exists():
        agents_path.write_text(DEFAULT_AGENTS_TEMPLATE, encoding="utf-8")
        created.append(agents_path)

    if created:
        for path in created:
            print(f"Created {path}")
    else:
        print("Workspace already initialized.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="experi",
        description="Independent queue-driven research agent runner.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    # run
    run_p = subparsers.add_parser(
        "run", help="Execute the first pending task in instructions.jsonl."
    )
    _add_common_queue_args(run_p)
    run_p.add_argument(
        "--cwd",
        default=".",
        help="Workspace directory (default: current working directory).",
    )
    run_p.add_argument(
        "--logs-dir",
        default=None,
        help="Directory for run logs (default: <queue_dir>/logs).",
    )
    run_p.add_argument(
        "--lock-file",
        default=None,
        help="Lockfile path (default: <queue_dir>/.experi.lock).",
    )
    run_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Show the next task and command without executing or modifying the queue.",
    )
    run_p.set_defaults(func=_cmd_run)

    # add
    add_p = subparsers.add_parser(
        "add", help="Append a new task to instructions.jsonl."
    )
    _add_common_queue_args(add_p)
    add_p.add_argument("--cwd", default=".", help="Workspace directory (default: .).")
    add_p.add_argument("--topic", default=None, help="Research topic.")
    add_p.add_argument("--prompt", default=None, help="Explicit prompt override.")
    add_p.add_argument("--model", default=None, help="Model name.")
    add_p.add_argument(
        "--backend",
        choices=VALID_BACKENDS,
        default=None,
        help="Backend CLI/SDK (default: inferred from --model, fallback agy).",
    )
    add_p.add_argument(
        "--mode",
        choices=VALID_MODES,
        default="cli",
        help="Execution mode (default: cli).",
    )
    add_p.add_argument(
        "--effort",
        choices=VALID_EFFORTS,
        default=None,
        help="Reasoning effort level (agy, claude, codex).",
    )
    add_p.add_argument(
        "--task-cwd",
        default=None,
        help="Optional working directory override for this task.",
    )
    add_p.add_argument(
        "--timeout",
        type=int,
        default=600,
        help="Timeout in seconds (default: 600).",
    )
    add_p.add_argument(
        "--max-retries",
        type=int,
        default=0,
        help="Retries before moving to failed.jsonl (default: 0).",
    )
    add_p.add_argument(
        "--no-sandbox",
        action="store_true",
        help="Disable --sandbox when running agy.",
    )
    add_p.add_argument(
        "--skip-permissions",
        action="store_true",
        help="Pass --dangerously-skip-permissions to the CLI.",
    )
    add_p.add_argument(
        "--output-format",
        choices=VALID_OUTPUT_FORMATS,
        default="json",
        help="Output format for CLI run (default: json).",
    )
    add_p.set_defaults(func=_cmd_add)

    # list
    list_p = subparsers.add_parser(
        "list", help="List pending tasks and done/failed counts."
    )
    _add_common_queue_args(list_p)
    list_p.add_argument("--cwd", default=".", help="Workspace directory (default: .).")
    list_p.set_defaults(func=_cmd_list)

    # init
    init_p = subparsers.add_parser(
        "init", help="Initialize instructions.jsonl (and optionally AGENTS.md)."
    )
    _add_common_queue_args(init_p)
    init_p.add_argument("--cwd", default=".", help="Workspace directory (default: .).")
    init_p.add_argument(
        "--with-agents",
        action="store_true",
        help="Also create a starter AGENTS.md if it does not exist.",
    )
    init_p.set_defaults(func=_cmd_init)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
