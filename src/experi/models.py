"""Data models and JSONL serialization for Experi tasks and run results."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
import uuid

VALID_MODES = ("cli", "sdk")
VALID_BACKENDS = ("agy", "claude", "codex")
VALID_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
VALID_OUTPUT_FORMATS = ("text", "json", "stream-json")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def infer_backend(model: str | None) -> str:
    """Infer a default CLI backend from a model name when backend is omitted."""
    if not model:
        return "agy"
    lowered = model.lower()
    if any(tok in lowered for tok in ("claude", "haiku", "sonnet", "opus", "fable")):
        return "claude"
    if any(
        tok in lowered
        for tok in ("codex", "gpt-", "o1", "o3", "o4", "sol", "luna", "terra", "astra")
    ):
        return "codex"
    return "agy"


@dataclass
class Task:
    """A single research instruction from instructions.jsonl."""

    topic: str | None = None
    prompt: str | None = None
    model: str | None = None
    mode: str = "cli"
    backend: str | None = None
    effort: str | None = None
    cwd: str | None = None
    timeout: int = 600
    sandbox: bool = True
    skip_permissions: bool = False
    output_format: str = "json"
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    retries: int = 0
    max_retries: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not (self.topic or self.prompt):
            raise ValueError("Task must define at least one of 'topic' or 'prompt'.")
        if self.mode not in VALID_MODES:
            raise ValueError(f"Invalid mode {self.mode!r}; expected one of {VALID_MODES}.")
        if self.backend is None:
            self.backend = infer_backend(self.model)
        if self.backend not in VALID_BACKENDS:
            raise ValueError(
                f"Invalid backend {self.backend!r}; expected one of {VALID_BACKENDS}."
            )
        if self.effort is not None and self.effort not in VALID_EFFORTS:
            raise ValueError(
                f"Invalid effort {self.effort!r}; expected one of {VALID_EFFORTS}."
            )
        if self.output_format not in VALID_OUTPUT_FORMATS:
            raise ValueError(
                f"Invalid output_format {self.output_format!r}; "
                f"expected one of {VALID_OUTPUT_FORMATS}."
            )
        if self.timeout <= 0:
            raise ValueError("timeout must be a positive integer (seconds).")
        if self.retries < 0 or self.max_retries < 0:
            raise ValueError("retries and max_retries must be non-negative.")

    @property
    def resolved_backend(self) -> str:
        return self.backend or infer_backend(self.model)

    def build_prompt(self) -> str:
        """Build the final prompt sent to the agent."""
        if self.prompt:
            return self.prompt
        return (
            f"Research task: {self.topic}\n\n"
            "Instructions:\n"
            "- Follow any AGENTS.md or CLAUDE.md conventions and the existing directory structure in this workspace.\n"
            "- Update or create the relevant research files cleanly and concisely.\n"
            "- Summarize what you researched and which files you created or updated."
        )

    def resolve_cwd(self, base_dir: Path) -> Path:
        """Resolve the task working directory relative to base_dir."""
        if not self.cwd:
            return base_dir.resolve()
        candidate = Path(self.cwd)
        if candidate.is_absolute():
            return candidate
        return (base_dir / candidate).resolve()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Task:
        if not isinstance(data, dict):
            raise ValueError("Each JSONL line must be a JSON object.")
        known_keys = {
            "topic",
            "prompt",
            "model",
            "mode",
            "backend",
            "effort",
            "cwd",
            "timeout",
            "sandbox",
            "skip_permissions",
            "output_format",
            "id",
            "retries",
            "max_retries",
        }
        kwargs: dict[str, Any] = {}
        extra: dict[str, Any] = {}
        for key, value in data.items():
            if key in known_keys:
                kwargs[key] = value
            else:
                extra[key] = value
        if extra:
            kwargs["extra"] = extra
        return cls(**kwargs)

    @classmethod
    def from_json_line(cls, line: str) -> Task:
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSONL line: {exc}") from exc
        return cls.from_dict(parsed)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"id": self.id}
        if self.topic is not None:
            payload["topic"] = self.topic
        if self.prompt is not None:
            payload["prompt"] = self.prompt
        if self.model is not None:
            payload["model"] = self.model
        payload["mode"] = self.mode
        payload["backend"] = self.resolved_backend
        if self.effort is not None:
            payload["effort"] = self.effort
        if self.cwd is not None:
            payload["cwd"] = self.cwd
        if self.timeout != 600:
            payload["timeout"] = self.timeout
        if not self.sandbox:
            payload["sandbox"] = False
        if self.skip_permissions:
            payload["skip_permissions"] = True
        if self.output_format != "json":
            payload["output_format"] = self.output_format
        if self.retries:
            payload["retries"] = self.retries
        if self.max_retries:
            payload["max_retries"] = self.max_retries
        payload.update(self.extra)
        return payload

    def to_json_line(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)


@dataclass
class RunResult:
    """Outcome of executing a single task."""

    task: Task
    backend: str
    command: list[str]
    exit_code: int
    stdout: str
    stderr: str
    started_at: str
    finished_at: str
    duration_s: float
    log_file: Path | None = None
    timed_out: bool = False
    error: str | None = None
    disposition: str = "pending"

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and self.error is None

    def to_audit_dict(self) -> dict[str, Any]:
        record = self.task.to_dict()
        record.update(
            {
                "status": "done" if self.ok else "failed",
                "backend": self.backend,
                "exit_code": self.exit_code,
                "timed_out": self.timed_out,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "duration_s": round(self.duration_s, 3),
                "log_file": str(self.log_file) if self.log_file else None,
            }
        )
        if self.error:
            record["error"] = self.error
        return record
