"""Unit tests for Experi v1."""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout

from experi.backends import build_cli_command, execute_sdk
from experi.cli import main
from experi.models import RunResult, Task, infer_backend, utc_now_iso
from experi.queue import LockBusyError, TaskQueue, workspace_lock
from experi.runner import run_next


class TestModelsAndCommands(unittest.TestCase):
    def test_backend_inference(self) -> None:
        self.assertEqual(infer_backend(None), "agy")
        self.assertEqual(infer_backend("gemini-4-neon"), "agy")
        self.assertEqual(infer_backend("haiku_5.5"), "claude")
        self.assertEqual(infer_backend("fable"), "claude")
        self.assertEqual(infer_backend("claude-sonnet-4-6"), "claude")
        self.assertEqual(infer_backend("gpt-5.4"), "codex")

    def test_task_validation(self) -> None:
        with self.assertRaises(ValueError):
            Task()  # missing topic and prompt
        with self.assertRaises(ValueError):
            Task(topic="x", mode="invalid")
        with self.assertRaises(ValueError):
            Task(topic="x", backend="unknown")
        with self.assertRaises(ValueError):
            Task(topic="x", timeout=0)

    def test_agy_command_default_sandbox(self) -> None:
        task = Task(
            topic="update diet research",
            backend="agy",
            model="gemini-4-neon",
            effort="medium",
            timeout=300,
        )
        cmd = build_cli_command(task, "prompt text")
        self.assertEqual(
            cmd,
            [
                "agy",
                "-p",
                "prompt text",
                "--mode",
                "auto",
                "--sandbox",
                "--model",
                "gemini-4-neon",
                "--effort",
                "medium",
                "--output-format",
                "json",
                "--print-timeout",
                "300s",
            ],
        )

    def test_agy_command_skip_permissions_overrides_sandbox(self) -> None:
        task = Task(topic="x", backend="agy", skip_permissions=True)
        cmd = build_cli_command(task, "p")
        self.assertIn("--dangerously-skip-permissions", cmd)
        self.assertNotIn("--sandbox", cmd)

    def test_agy_short_model_alias(self) -> None:
        task = Task(topic="x", backend="agy", model="hydrogen", effort="low")
        cmd = build_cli_command(task, "p")
        self.assertIn("gemini-4-hydrogen-low", cmd)

    def test_codex_short_model_alias(self) -> None:
        task = Task(topic="x", model="sol", effort="low")
        self.assertEqual(task.resolved_backend, "codex")
        cmd = build_cli_command(task, "p")
        self.assertIn("gpt-6.2-sol", cmd)
        self.assertIn('model_reasoning_effort="low"', cmd)

    def test_claude_and_codex_commands(self) -> None:
        claude_task = Task(topic="x", model="haiku_5.5", mode="cli")
        self.assertEqual(claude_task.resolved_backend, "claude")
        self.assertEqual(
            build_cli_command(claude_task, "hello"),
            [
                "claude",
                "-p",
                "hello",
                "--model",
                "haiku_5.5",
                "--output-format",
                "json",
                "--permission-mode",
                "acceptEdits",
            ],
        )

        codex_task = Task(topic="x", model="gpt-5-codex", mode="cli")
        self.assertEqual(codex_task.resolved_backend, "codex")
        self.assertEqual(
            build_cli_command(codex_task, "hello"),
            [
                "codex",
                "exec",
                "--skip-git-repo-check",
                "--sandbox",
                "workspace-write",
                "--model",
                "gpt-5-codex",
                "--json",
                "hello",
            ],
        )


class TestQueueAndLocking(unittest.TestCase):
    def test_queue_ignores_comments_and_pops_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qpath = Path(tmp) / "instructions.jsonl"
            qpath.write_text(
                "\n# comment line\n"
                '{"id":"t1","topic":"first"}\n'
                '{"id":"t2","topic":"second"}\n',
                encoding="utf-8",
            )
            queue = TaskQueue(qpath)
            pending = queue.list_pending()
            self.assertEqual([t.id for t in pending], ["t1", "t2"])

            first = queue.peek_first()
            assert first is not None
            self.assertEqual(first.id, "t1")

            queue.pop_first()
            remaining = queue.list_pending()
            self.assertEqual([t.id for t in remaining], ["t2"])

    def test_lock_contention(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / ".experi.lock"
            with workspace_lock(lock_path):
                with self.assertRaises(LockBusyError):
                    with workspace_lock(lock_path):
                        pass


class TestRunner(unittest.TestCase):
    def _fake_result(
        self, task: Task, exit_code: int = 0, error: str | None = None
    ) -> RunResult:
        now = utc_now_iso()
        return RunResult(
            task=task,
            backend=task.resolved_backend,
            command=["fake-cli", "-p", "prompt"],
            exit_code=exit_code,
            stdout="ok output" if exit_code == 0 else "",
            stderr="" if exit_code == 0 else "boom",
            started_at=now,
            finished_at=now,
            duration_s=0.12,
            error=error,
        )

    def test_empty_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qpath = Path(tmp) / "instructions.jsonl"
            task, result, cmd = run_next(qpath, Path(tmp))
            self.assertIsNone(task)
            self.assertIsNone(result)
            self.assertIsNone(cmd)

    def test_dry_run_does_not_mutate_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            qpath = Path(tmp) / "instructions.jsonl"
            qpath.write_text('{"id":"t1","topic":"diet"}\n', encoding="utf-8")

            task, result, cmd = run_next(qpath, Path(tmp), dry_run=True)
            assert task is not None and cmd is not None
            self.assertEqual(task.id, "t1")
            self.assertIsNone(result)
            self.assertEqual(cmd[0], "agy")
            self.assertEqual(len(TaskQueue(qpath).list_pending()), 1)

    def test_success_moves_first_to_done_and_writes_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            qpath = root / "instructions.jsonl"
            qpath.write_text(
                '{"id":"t1","topic":"first"}\n{"id":"t2","topic":"second"}\n',
                encoding="utf-8",
            )

            task, result, _ = run_next(
                qpath,
                root,
                executor=lambda t, p, c: self._fake_result(t, exit_code=0),
            )
            assert task is not None and result is not None
            self.assertTrue(result.ok)
            self.assertEqual(result.disposition, "done")
            assert result.log_file is not None
            self.assertTrue(result.log_file.exists())

            queue = TaskQueue(qpath)
            self.assertEqual([t.id for t in queue.list_pending()], ["t2"])
            done_lines = queue.done_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(done_lines), 1)
            self.assertEqual(json.loads(done_lines[0])["id"], "t1")

    def test_failure_with_retry_then_failed_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            qpath = root / "instructions.jsonl"
            qpath.write_text(
                '{"id":"t1","topic":"flaky","max_retries":1}\n',
                encoding="utf-8",
            )
            queue = TaskQueue(qpath)

            # Attempt 1 fails -> stays in queue with retries=1
            _, r1, _ = run_next(
                qpath,
                root,
                executor=lambda t, p, c: self._fake_result(t, exit_code=1),
            )
            assert r1 is not None
            self.assertEqual(r1.disposition, "retrying")
            pending = queue.list_pending()
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0].retries, 1)
            self.assertFalse(queue.failed_path.exists())

            # Attempt 2 fails -> popped to failed.jsonl
            _, r2, _ = run_next(
                qpath,
                root,
                executor=lambda t, p, c: self._fake_result(t, exit_code=1),
            )
            assert r2 is not None
            self.assertEqual(r2.disposition, "failed")
            self.assertEqual(queue.list_pending(), [])
            failed_lines = queue.failed_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(failed_lines), 1)
            self.assertEqual(json.loads(failed_lines[0])["status"], "failed")

    def test_sdk_mode_non_agy_returns_clear_error(self) -> None:
        task = Task(topic="test", backend="claude", mode="sdk")
        res = execute_sdk(task, "hello", Path("."))
        self.assertFalse(res.ok)
        self.assertIn("mode='cli'", res.error or "")


class TestCLI(unittest.TestCase):
    def test_init_add_list_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["init", "--cwd", tmp, "--with-agents"])
            self.assertEqual(rc, 0)
            self.assertTrue((Path(tmp) / "instructions.jsonl").exists())
            self.assertTrue((Path(tmp) / "AGENTS.md").exists())

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(
                    [
                        "add",
                        "--cwd",
                        tmp,
                        "--topic",
                        "update diet research",
                        "--backend",
                        "agy",
                        "--effort",
                        "medium",
                    ]
                )
            self.assertEqual(rc, 0)

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["list", "--cwd", tmp])
            self.assertEqual(rc, 0)
            self.assertIn("Pending: 2", buf.getvalue())

            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = main(["run", "--cwd", tmp, "--dry-run"])
            self.assertEqual(rc, 0)
            self.assertIn("[dry-run] command=agy -p", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
