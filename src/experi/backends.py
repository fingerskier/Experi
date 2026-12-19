"""Execution backends for Experi (agy, claude, codex CLIs and optional agy SDK)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import shutil
import subprocess
import time

from experi.models import RunResult, Task, utc_now_iso


AGY_MODEL_ALIASES: dict[str, str] = {
    "hydrogen": "gemini-4-hydrogen",
    "neon": "gemini-4-neon",
    "carbon": "gemini-4-carbon",
    "helium": "gemini-helium",
}

CODEX_MODEL_ALIASES: dict[str, str] = {
    "sol": "gpt-6.2-sol",
    "luna": "gpt-6-luna",
    "terra": "gpt-6.1-terra",
    "astra": "gpt-6.3-astra",
}


def resolve_agy_model(model: str | None, effort: str | None) -> str | None:
    """Resolve short agy model aliases (e.g. 'hydrogen') to full model IDs."""
    if not model:
        return None
    base = AGY_MODEL_ALIASES.get(model.lower())
    if base is None:
        return model
    tier = effort if effort in ("low", "medium", "high", "xhigh") else "medium"
    return f"{base}-{tier}"


def resolve_codex_model(model: str | None) -> str | None:
    """Resolve short codex model aliases (e.g. 'sol', 'luna') to full slugs."""
    if not model:
        return None
    return CODEX_MODEL_ALIASES.get(model.lower(), model)


def build_cli_command(task: Task, prompt: str) -> list[str]:
    """Build the subprocess command list for a CLI-mode task."""
    backend = task.resolved_backend

    if backend == "agy":
        cmd = ["agy", "-p", prompt, "--mode", "auto"]
        if task.skip_permissions:
            cmd.append("--dangerously-skip-permissions")
        elif task.sandbox:
            cmd.append("--sandbox")
        resolved_model = resolve_agy_model(task.model, task.effort)
        if resolved_model:
            cmd.extend(["--model", resolved_model])
        if task.effort:
            cmd.extend(["--effort", task.effort])
        if task.output_format:
            cmd.extend(["--output-format", task.output_format])
        if task.timeout:
            cmd.extend(["--print-timeout", f"{task.timeout}s"])
        return cmd

    if backend == "claude":
        cmd = ["claude", "-p", prompt]
        if task.model:
            cmd.extend(["--model", task.model])
        if task.effort and task.effort != "none":
            cmd.extend(["--effort", task.effort])
        if task.output_format in ("text", "json", "stream-json"):
            cmd.extend(["--output-format", task.output_format])
        if task.skip_permissions:
            cmd.append("--dangerously-skip-permissions")
        else:
            cmd.extend(["--permission-mode", "acceptEdits"])
        return cmd

    if backend == "codex":
        cmd = ["codex", "exec", "--skip-git-repo-check"]
        if task.skip_permissions:
            cmd.append("--dangerously-bypass-approvals-and-sandbox")
        elif task.sandbox:
            cmd.extend(["--sandbox", "workspace-write"])
        resolved_model = resolve_codex_model(task.model)
        if resolved_model:
            cmd.extend(["--model", resolved_model])
        if task.effort:
            cmd.extend(["-c", f'model_reasoning_effort="{task.effort}"'])
        if task.output_format in ("json", "stream-json"):
            cmd.append("--json")
        cmd.append(prompt)
        return cmd

    raise ValueError(f"Unsupported CLI backend: {backend!r}")


def execute_cli(task: Task, prompt: str, cwd: Path) -> RunResult:
    """Run a task via its configured CLI binary."""
    backend = task.resolved_backend
    cmd = build_cli_command(task, prompt)
    started_at = utc_now_iso()
    t0 = time.monotonic()

    if shutil.which(cmd[0]) is None:
        return RunResult(
            task=task,
            backend=backend,
            command=cmd,
            exit_code=127,
            stdout="",
            stderr="",
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_s=time.monotonic() - t0,
            error=f"CLI binary {cmd[0]!r} not found in PATH.",
        )

    try:
        completed = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=task.timeout,
            check=False,
        )
        return RunResult(
            task=task,
            backend=backend,
            command=cmd,
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_s=time.monotonic() - t0,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = (
            exc.stdout.decode("utf-8", errors="replace")
            if isinstance(exc.stdout, bytes)
            else (exc.stdout or "")
        )
        stderr = (
            exc.stderr.decode("utf-8", errors="replace")
            if isinstance(exc.stderr, bytes)
            else (exc.stderr or "")
        )
        return RunResult(
            task=task,
            backend=backend,
            command=cmd,
            exit_code=124,
            stdout=stdout,
            stderr=stderr,
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_s=time.monotonic() - t0,
            timed_out=True,
            error=f"Command timed out after {task.timeout}s.",
        )


def execute_sdk(task: Task, prompt: str, cwd: Path) -> RunResult:
    """Run a task via an optional Python Agent SDK (google-antigravity for agy)."""
    backend = task.resolved_backend
    started_at = utc_now_iso()
    t0 = time.monotonic()
    cmd = [f"sdk:{backend}"]

    if backend != "agy":
        return RunResult(
            task=task,
            backend=backend,
            command=cmd,
            exit_code=2,
            stdout="",
            stderr="",
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_s=time.monotonic() - t0,
            error=(
                f"SDK mode is currently only wired for backend='agy' (google-antigravity). "
                f"Use mode='cli' for backend={backend!r}."
            ),
        )

    try:
        from google.antigravity import (  # type: ignore[import-not-found]
            Agent,
            CapabilitiesConfig,
            LocalAgentConfig,
        )
    except ImportError:
        return RunResult(
            task=task,
            backend=backend,
            command=cmd,
            exit_code=2,
            stdout="",
            stderr="",
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_s=time.monotonic() - t0,
            error=(
                "Optional package 'google-antigravity' is not installed. "
                "Install it with `pip install google-antigravity` (requires GEMINI_API_KEY, "
                "Vertex AI, or a local model), or set mode='cli' to use your local `agy` login."
            ),
        )

    async def _run() -> str:
        config_kwargs: dict = {
            "capabilities": CapabilitiesConfig(),
            "working_directory": str(cwd),
        }
        if task.model:
            config_kwargs["model"] = task.model
        config = LocalAgentConfig(**config_kwargs)
        async with Agent(config) as agent:
            response = await agent.chat(prompt)
            chunks: list[str] = []
            async for token in response:
                chunks.append(token)
            return "".join(chunks)

    try:
        output = asyncio.run(asyncio.wait_for(_run(), timeout=task.timeout))
        return RunResult(
            task=task,
            backend=backend,
            command=cmd,
            exit_code=0,
            stdout=output,
            stderr="",
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_s=time.monotonic() - t0,
        )
    except asyncio.TimeoutError:
        return RunResult(
            task=task,
            backend=backend,
            command=cmd,
            exit_code=124,
            stdout="",
            stderr="",
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_s=time.monotonic() - t0,
            timed_out=True,
            error=f"SDK execution timed out after {task.timeout}s.",
        )
    except Exception as exc:  # noqa: BLE001
        return RunResult(
            task=task,
            backend=backend,
            command=cmd,
            exit_code=1,
            stdout="",
            stderr=str(exc),
            started_at=started_at,
            finished_at=utc_now_iso(),
            duration_s=time.monotonic() - t0,
            error=str(exc),
        )


def execute_task(task: Task, prompt: str, cwd: Path) -> RunResult:
    """Dispatch task execution according to task.mode."""
    if task.mode == "sdk":
        return execute_sdk(task, prompt, cwd)
    return execute_cli(task, prompt, cwd)
