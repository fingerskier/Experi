# Experi

Independent queue-driven research agent runner with first-class `agy`, `claude`, and `codex` CLI support.

## Features
- **Runs independently** via `systemd` user timers / file-change path triggers or `cron`.
- **Adheres to `AGENTS.md` / `CLAUDE.md` and workspace structure** by executing the agent directly in the target workspace directory.
- **JSONL instructions queue (`instructions.jsonl`)** — processes the first pending task on each run, with:
  - `fcntl.flock` lockfile (`.experi.lock`) so overlapping triggers never duplicate work.
  - Atomic queue rewrites and `done.jsonl` / `failed.jsonl` audit trails.
  - Optional per-task `max_retries` and per-run logs in `logs/`.
- **Pluggable backends** — supports `agy` (default, using your local `agy` login), `claude`, and `codex` CLIs, plus an optional `mode: "sdk"` adapter for the `google-antigravity` Python SDK.

## Quickstart

Requires Python 3.10+ (zero third-party Python dependencies for CLI mode).

### Via `npx` (Node 18+ + Python 3.10+)
```bash
npx experi-agent init --with-agents
npx experi-agent add --topic "update diet research" --backend agy --model hydrogen --effort medium
npx experi-agent list
npx experi-agent run --dry-run
npx experi-agent run
```

Or install globally (`npm install -g experi-agent`) to use the `experi` command directly.

### Via Python (`pip`)
```bash
pip install -e .
experi run --dry-run
# Or without installing:
PYTHONPATH=src python3 -m experi run --dry-run
```

## JSONL Schema

### `instructions.jsonl` (Input Queue)

Each non-empty line (lines starting with `#` are ignored) is a JSON object representing one research job. Each `experi run` processes the **first** pending line.

```jsonl
{"topic": "Neuroscience of the link between emotions and decision-making", "backend": "agy", "model": "neon", "effort": "low"}
{"topic": "Neuroscience of the link between emotions and decision-making", "backend": "claude", "model": "fable", "effort": "low"}
{"topic": "Neuroscience of the link between emotions and decision-making", "backend": "codex", "model": "astra", "effort": "low"}
```

| Field | Type | Required | Default | Description |
| --- | --- | --- | --- | --- |
| `topic` | `string` | Yes* | `null` | Research topic (*required unless `prompt` is set). Rendered into the default workspace-aware research prompt. |
| `prompt` | `string` | No* | `null` | Explicit prompt override instead of the default `topic` template. |
| `backend` | `string` | No | inferred from `model`, else `"agy"` | One of `"agy"`, `"claude"`, `"codex"`. |
| `mode` | `string` | No | `"cli"` | `"cli"` (recommended — uses local CLI logins) or `"sdk"` (optional `google-antigravity` Python SDK). |
| `model` | `string` | No | backend default | Full model ID or short alias (see below). |
| `effort` | `string` | No | unset | Reasoning effort: `"none"`, `"low"`, `"medium"`, `"high"`, `"xhigh"`, `"max"`. Mapped to `--effort` (+ model tier on `agy`), `--effort` on `claude`, and `-c model_reasoning_effort=...` on `codex`. |
| `cwd` | `string` | No | workspace dir | Optional relative or absolute working directory override for this task. |
| `timeout` | `int` | No | `600` | Per-run timeout in seconds (also passed to `agy --print-timeout`). |
| `sandbox` | `bool` | No | `true` | Enables sandboxing (`--sandbox` on `agy`, `--sandbox workspace-write` on `codex`). Ignored when `skip_permissions` is `true`. |
| `skip_permissions` | `bool` | No | `false` | Passes `--dangerously-skip-permissions` (`agy`/`claude`) or `--dangerously-bypass-approvals-and-sandbox` (`codex`). |
| `output_format` | `string` | No | `"json"` | `"text"`, `"json"`, or `"stream-json"`. |
| `id` | `string` | No | auto-generated | 10-character task ID used in logs and audit records. |
| `retries` | `int` | No | `0` | Current retry count (managed automatically by Experi). |
| `max_retries` | `int` | No | `0` | Number of retries before moving a failing task to `failed.jsonl`. |

Any additional custom keys on a JSONL object are preserved through `done.jsonl` / `failed.jsonl`.

#### Model Inference & Short Aliases
- **Backend inference** (when `backend` is omitted):
  - Contains `claude`, `haiku`, `sonnet`, `opus`, or `fable` → `claude`
  - Contains `codex`, `gpt-`, `o1`, `o3`, `o4`, `sol`, `luna`, `terra`, or `astra` → `codex`
  - Otherwise → `agy`
- **`agy` short aliases:** `hydrogen` → `gemini-4-hydrogen-<tier>`, `neon` → `gemini-4-neon-<tier>`, `carbon` → `gemini-4-carbon-<tier>`, `helium` → `gemini-helium-<tier>` (where `<tier>` comes from `effort`, defaulting to `medium`).
- **`codex` short aliases:** `sol` → `gpt-6.2-sol`, `luna` → `gpt-6-luna`, `terra` → `gpt-6.1-terra`, `astra` → `gpt-6.3-astra`.
- **`claude` aliases:** Passed directly to `claude --model` (e.g., `haiku`, `sonnet`, `opus`, `fable`, or full model IDs).

### `done.jsonl` and `failed.jsonl` (Audit Trails)

Completed tasks are popped from `instructions.jsonl` and appended to `done.jsonl`; tasks that exhaust `max_retries` are popped and appended to `failed.jsonl`. Each audit record contains all task fields plus:

- `status`: `"done"` or `"failed"`
- `exit_code`: process exit code (`124` on timeout, `127` if CLI binary missing)
- `timed_out`: boolean
- `started_at`, `finished_at`: UTC ISO-8601 timestamps
- `duration_s`: elapsed seconds
- `log_file`: path to the full run log in `logs/`
- `error`: error message (present when an execution error or timeout occurred)

## Scheduling & Triggers

### Option 1: `systemd` user timer + path trigger (recommended on Linux / Omarchy)
Templates live in [examples/systemd/](examples/systemd/):

```bash
mkdir -p ~/.config/systemd/user
cp examples/systemd/experi.{service,timer,path} ~/.config/systemd/user/
# Edit WorkingDirectory / PathChanged if needed, then enable:
systemctl --user daemon-reload
systemctl --user enable --now experi.timer experi.path
```

### Option 2: `cron`

```cron
0 * * * * cd /path/to/workspace && PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin" experi run
```

## Development & Tests

```bash
npm test
# or:
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
