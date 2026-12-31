# mini-agent

English | [简体中文](README.md)

A tiny coding agent written from scratch in Python: it streams OpenAI-compatible models, reads and writes files and runs commands in a model ↔ tool loop, persists conversations in a branching append-only JSONL session tree, and supports context compaction, tool approval, skills / prompt templates, sub-agents, MCP stdio tools, and built-in evals.

The project is split into three packages with one-way dependencies guarded by tests:

| Package | Responsibility | Depends on |
| --- | --- | --- |
| `mini_agent` | Pure kernel: messages, events, provider protocol, tool protocol, agent loop, harness, session tree | Standard library only |
| `mini_ai` | Model access: OpenAI-compatible streaming client, error classification, retries/backoff, deterministic FakeProvider | `mini_agent` + `httpx` |
| `mini_coding` | Coding application layer: CodingSession wiring, built-in tools, approvals, compaction, system prompt, skills, trust, sub-agents, MCP, CLI, evals | Both above + `rich` |

> The design is inspired by agent frameworks such as Pi / Tau (loop kernel, streaming events, tool protocol, session tree, layered dependencies). The code is an independent implementation and does not copy upstream source.

## Features

- **Three-layer packages**: `mini_agent` has zero external dependencies; `tests/test_architecture.py` uses AST assertions to keep the kernel free of `rich`/`httpx`/`mini_ai`/`mini_coding`
- **Streaming events**: text, reasoning (`reasoning_content`), and tool calls are parsed as streams; agent events and provider events are separate layers
- **Pure kernel loop**: `run_agent_loop` only depends on protocols and hooks (`before_tool_call`, `on_message`, steering / follow_up) and knows nothing about compaction, approval, or session files
- **AgentHarness**: the single state owner (messages, steering / follow_up queues, cancel token, event subscribers, history repair); `prompt()` is an async generator
- **Parallel tool calls**: multiple `tool_call`s in one turn are approved sequentially but executed concurrently, with results and `ToolFinished` delivered in original call order; disable with `--no-parallel-tools` or `MINI_PARALLEL_TOOLS=0`
- **REPL steering and `/cancel`**: while a prompt is running in an interactive terminal, plain text injects steering and `/cancel` aborts the run; non-TTY sessions disable concurrent stdin reads
- **REPL multiline input and history**: a trailing backslash `\` continues on the next line; history persists to `~/.mini-agent/history.jsonl` (max 500 entries and 256KB), `/history [count]` shows it, and readline syncs arrow-key history when available
- **Reliability and usage**: provider error classification (`status` / `retryable` / `retry_after`), cancellable exponential backoff retries, per-turn and cumulative token usage; one shared `httpx.AsyncClient`; configurable `request_timeout`; explicit SSE `error` fields and `finish_reason=length` truncation; automatic one-time retry without `stream_options` when an endpoint rejects it with HTTP 400/422
- **6 built-in tools + sub-agent + MCP**: `read` / `write` / `edit` / `bash` / `glob` / `grep` (`grep` supports `glob` filtering), the `agent` sub-agent tool, and tools from any MCP stdio server (`mcp__<server>__<tool>`)
- **Approval modes**: `ask` / `auto` / `readonly`, with unified diff previews for writes/edits; `a` remembers only the current `bash` command but remembers the tool name for other tools
- **Command policy and audit log**: `config.toml [policy]` supports `deny_commands` / `allow_commands` regexes; deny rules apply in every mode (including `--yolo`), allow-list bypass only applies in `ask` mode; every tool decision is appended to `~/.mini-agent/audit.jsonl` (`call_id` / `session_id`, redacted, 5MB rotation keeping 3 backups `.1`–`.3`, `0o600` permissions)
- **Session tree v2**: every entry has `id/parent_id`; `/tree`, `/fork`, `/label`, compaction and model-change entries; v1 sessions migrate automatically; `mini sessions --prune [--keep N]` cleans old sessions (including `sessions/subagents/`)
- **Hardening and security boundaries**: atomic writes for `write` / `edit` / history / eval saves / session headers; consistent redaction of error messages and audit logs via `mini_ai.redact` (model output and tool bodies are not globally redacted); `read` detects NUL bytes across the whole streamed file; MCP tool output is capped at 20,000 chars (head + tail kept); POSIX warning when `config.toml` is readable by other users (`chmod 600` hint)
- **CLI experience**: `--config PATH` for the main CLI and `mini eval`; `mini doctor [--config] [--cwd] [--json]` checks Python, config, API key, workspace, trust, state directory, and MCP configuration
- **Context compaction**: token estimation triggers a threshold; older messages are summarized into one message and a `compaction` entry is appended; split points never separate a tool_call from its result; even when the newest message alone exceeds the budget, older messages are still summarized
- **Deterministic system prompt**: base → workspace/platform → tool conventions → AGENTS.md → skills index
- **Skills / prompt templates / trust**: `SKILL.md` and Markdown templates with `$ARGUMENTS` / `$@` / `$1..$9` / `$$`; project resources (including `.mcp.json`) require trust
- **Sub-agents**: the `agent` tool runs subtasks in an isolated context and session file (`explore` read-only / `general` full), with a depth limit and forwarded events
- **MCP stdio client**: standard-library `asyncio` subprocess + newline-delimited JSON-RPC 2.0; handshake, `tools/list`, `tools/call`; per-server failure isolation; config parse warnings; stderr tail in error messages
- **Evals**: 10 built-in TOML tasks (seed files + checks + command checks); `mini eval` prints a rich table or `--json`, supports `--save` baselines and `--compare` (table / JSON); a `deepseek-chat` baseline is included
- **Testability**: 367 tests with no network access; provider tests use httpx `MockTransport`, loop tests use `FakeProvider`, and `tests/test_e2e.py` launches the real CLI in a subprocess against a local mock SSE server; coverage gate 90%, strict mypy over `src` and `tests`
- **Engineering governance**: `Makefile` (`make gate`), pre-commit, GitHub Actions CI (Ubuntu / Windows / macOS + version consistency + wheel smoke + actionlint), Security workflow (bandit / pip-audit / gitleaks), CODE_OF_CONDUCT / CODEOWNERS, bilingual docs

## Architecture

```
                    ┌──────────────────────────────────────────────┐
                    │                mini_coding                   │
                    │ CLI / REPL / commands / render / approvals / │
                    │ compaction / skills / sub-agent / MCP / eval │
                    └───────────────┬──────────────────────────────┘
                                    │
              ┌─────────────────────┴─────────────────────┐
              ▼                                           ▼
      ┌───────────────┐                          ┌────────────────┐
      │    mini_ai    │                          │   mini_agent   │
      │ OpenAI compat │ ───────────────────────▶ │ loop / harness │
      │ retry / errors│                          │ events / tools │
      │ FakeProvider  │                          │ session tree   │
      └───────────────┘                          └────────────────┘
```

Dependencies always point `mini_coding → mini_ai → mini_agent`; the kernel uses only the standard library.

## Quick start

Requires Python >= 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
export OPENAI_API_KEY=sk-...        # PowerShell: $env:OPENAI_API_KEY = "sk-..."

# One-shot prompt
uv run mini "Read README.md and summarize it"

# Interactive REPL (/help for slash commands, trailing \ continues, /history shows history)
uv run mini

# Auto-approve every tool (for controlled directories or demos)
uv run mini --yolo --cwd . "Fix the off-by-one bug in math_utils.py"

# Continue the latest session / use a specific session file
uv run mini --continue
uv run mini --session .mini-agent/demo.jsonl "Continue where we left off"

# Read-only mode: only read / glob / grep
uv run mini --readonly "Outline the project structure"

# Environment self-check (also supports --json / --config PATH / --cwd PATH)
uv run mini doctor
```

Any OpenAI-compatible endpoint works (DeepSeek, Qwen, Ollama, vLLM, ...):

```bash
export MINI_BASE_URL=http://localhost:11434/v1
export MINI_API_KEY=ollama            # any value for local servers
export MINI_MODEL=qwen2.5-coder:7b
uv run mini "Write a quicksort"
```

### Environment variables

| Variable | Description | Default |
| --- | --- | --- |
| `OPENAI_API_KEY` / `MINI_API_KEY` | API key (`MINI_API_KEY` takes precedence) | none |
| `MINI_BASE_URL` | OpenAI-compatible endpoint | `https://api.openai.com/v1` |
| `MINI_MODEL` | Model name | `gpt-4o-mini` |
| `MINI_CONTEXT_LIMIT` | Context token budget (auto-compacts above 80%) | `128000` |
| `MINI_APPROVAL` | Approval mode: `ask` / `auto` / `readonly` | `ask` |
| `MINI_PARALLEL_TOOLS` | Parallel tool calls: `0/false/off/no` disables, `1/true/on/yes` enables | enabled |
| `MINI_REQUEST_TIMEOUT` | Per-request timeout in seconds (positive) | `120` |
| `MINI_HOME` | User state directory (config, sessions, trust, skills, ...) | `~/.mini-agent` |

### Configuration file `~/.mini-agent/config.toml`

`config.toml` is the unified user-level configuration entry point (`MINI_HOME` redirects it):

```toml
# ~/.mini-agent/config.toml
api_key = "sk-..."
base_url = "https://api.deepseek.com/v1"
model = "deepseek-chat"
approval = "ask"            # ask / auto / readonly
max_turns = 12
context_limit = 128000
compact_threshold = 0.8
compaction_enabled = true
retry_max_attempts = 3
request_timeout = 120
agents_md = true
parallel_tools = true
audit_log = true

[policy]
# Any bash command matching these regexes is denied in every mode (including --yolo)
deny_commands = ['rm\s+-rf', 'git\s+push\s+--force']
# In ask mode, bash commands matching these regexes are auto-approved (allow list)
allow_commands = ['^pytest\b', '^python -m pytest\b']

[mcp_servers.filesystem]
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "."]
env = { NODE_NO_WARNINGS = "1" }
timeout_seconds = 30
```

- Precedence: **CLI flags > environment variables > `config.toml` > built-in defaults**
- Defaults to `$MINI_HOME/config.toml`; use `--config PATH` (main CLI and `mini eval`) for another path
- `--no-compact`, `--no-agents-md`, `--no-parallel-tools` override the file only when explicitly passed
- Unknown keys, type errors, invalid `approval`, invalid `[policy]` regexes, missing `command` or non-positive `timeout_seconds` in `mcp_servers.<name>` raise `ConfigError` and exit with code 2
- On POSIX, a config file readable by group/others (`mode & 0o077`) logs a `chmod 600` warning without blocking startup
- Storing `api_key` in a local file is convenient for development; protect the file or use environment variables in CI / shared environments

### CLI flags

| Flag | Description |
| --- | --- |
| `-m/--model` | Override the model name |
| `--base-url` | Override the endpoint URL |
| `--config PATH` | Path to `config.toml` (default `$MINI_HOME/config.toml`) |
| `--cwd` | Tool workspace directory (default: current directory) |
| `--session PATH` | Use or create a session file |
| `--continue` | Resume the most recent session |
| `--max-turns N` | Maximum model turns per prompt (default 12) |
| `--context-limit N` | Context token budget |
| `--no-compact` | Disable automatic compaction |
| `--no-session` | Do not persist messages |
| `--no-retry` | Disable provider retries |
| `--no-agents-md` | Do not load AGENTS.md |
| `--no-parallel-tools` | Run tool calls one at a time |
| `--yolo` | Same as approval mode `auto` |
| `--readonly` | Same as approval mode `readonly` |
| `--version` | Print version |

Subcommands:

- `mini eval [--tasks DIR] [--filter TEXT] [--json] [--timeout SEC] [--save PATH] [--compare PATH] [--config PATH]`: run evals, save baselines, compare
- `mini sessions [--prune] [--keep N]`: list saved sessions; `--prune` deletes old ones (keeps the newest 20 in each session directory by default, `--keep` requires `--prune`, also prunes `sessions/subagents/`)
- `mini doctor [--config PATH] [--cwd PATH] [--json]`: environment self-check; exits 1 when any check fails, 0 otherwise (`warn` is not a failure)

While a prompt is running in an interactive TTY you can keep typing: plain text injects steering for the next model request, `/cancel` aborts the current run, and `exit` / `quit` exit.

A trailing backslash `\` continues input on the next line (prompt `... `), joined with a newline; an empty continuation line ends input, and Ctrl-C / EOF during a continuation cancels the whole input instead of submitting the partial text. History is appended to `~/.mini-agent/history.jsonl` (max 500 entries and 256KB, consecutive duplicates deduplicated, always keeps the newest entry); `/exit` and `/quit` are not recorded. readline-capable environments sync arrow-key history; Windows' standard library has no `readline`, so arrow-key history is unavailable there, but `/history` still works.

### Slash commands

| Command | Description |
| --- | --- |
| `/help` | List all commands |
| `/history [count]` | Show recent history entries (default 20) |
| `/usage` | Cumulative tokens and turns for this session |
| `/tools` | List registered tools (including `agent` and `mcp__*`) |
| `/skills` | List available skills |
| `/mcp` | List connected MCP servers and tools |
| `/prompt [name] [args]` | List or expand a prompt template and send it |
| `/model [name]` | Show or switch the model (records a `model_change` entry) |
| `/compact` | Compact the context manually (records a `compaction` entry) |
| `/tree` | Render the session tree with rich (active path highlighted) |
| `/fork <entry-id>` | Move the active leaf to an earlier entry and replay messages |
| `/label <entry-id> <text>` | Attach a label to an entry |
| `/new` | Create and switch to a new session file |
| `/sessions` | List saved session files |
| `/resume <id\|number>` | Resume a saved session |
| `/exit` / `/quit` | Exit |

## Tools

| Tool | Arguments | Description |
| --- | --- | --- |
| `read` | `path`, `start_line?`, `end_line?` | Streams text files up to 400 lines / 20,000 chars; detects NUL bytes across the whole streamed file and rejects binary files |
| `write` | `path`, `content` | Atomically creates or overwrites a file (temp file + `os.replace`), creating parent directories |
| `edit` | `path`, `old_string`, `new_string`, `replace_all?` | Exact replacement (atomic write; failures leave the original untouched); multiple matches require `replace_all` |
| `bash` | `command`, `timeout_seconds?` | Runs a command in the workspace (POSIX `/bin/sh -c`; Windows PowerShell `-NoLogo -NoProfile -NonInteractive -Command`, falling back to `cmd /c`), default 60s timeout, keeps head and tail of output, kills the whole process tree on timeout/cancel |
| `glob` | `pattern`, `path?` | Find files by glob, up to 200 results |
| `grep` | `pattern`, `path?`, `glob?` | Regex search in file contents, up to 50 matches, skips `.git`/`.venv`/`__pycache__` |
| `agent` | `task`, `agent?` (`explore` \| `general`) | Sub-agent tool, see below |
| `mcp__<server>__<tool>` | Defined by the remote MCP server | MCP tool; output over 20,000 chars keeps head and tail with a truncation marker |

All file paths are `resolve()`d and must stay inside the workspace to prevent `../` escapes. Note this is not a sandbox: `bash` can still run arbitrary commands.

On Windows the `bash` tool prefers PowerShell 7 (`pwsh`), then Windows PowerShell, and wraps scripts to force UTF-8 output and exit codes; the system prompt injects the current `Platform` / `Shell` plus PowerShell syntax hints (`;` instead of `&&`), and tool descriptions mention the active shell.

## Approval modes

| Mode | Read-only tools (`read` / `glob` / `grep`) | Other tools (`write` / `edit` / `bash` / `agent` / `mcp__*`) |
| --- | --- | --- |
| `ask` (default) | Allowed | Prompts; `a` / `always` remembers within this process |
| `auto` (`--yolo`) | Allowed | Allowed |
| `readonly` (`--readonly`) | Allowed | Denied and returned to the model as an error |

- `a` / `always` remembers only the exact `bash` command text; other tools are remembered by tool name for the session
- Approval is injected through the kernel `before_tool_call` hook; the loop itself contains no policy
- `write` / `edit` show a unified diff (truncated to 60 lines), `bash` shows `$ command`, `mcp__*` shows JSON arguments
- Non-interactive one-shot runs deny non-read-only calls by default and hint at `--yolo`
- After the parent approves an `agent` call, sub-agent tool calls share the same approval hook; `explore` sub-agents only have read-only tools

## Command policy and audit log

`config.toml [policy]` matches the `bash` tool `command` with Python regexes (`re.search`):

| Config | Semantics |
| --- | --- |
| `deny_commands` | Any match is denied, takes precedence over `allow_commands`, and applies in `ask` / `auto` (`--yolo`) / `readonly` |
| `allow_commands` | Only in `ask` mode, matching `bash` commands skip confirmation; `readonly` still denies all non-read-only tools |

- Policy runs in the `before_tool_call` hook; sub-agent tool calls share the hook and are constrained the same way
- Denied calls return `Tool call denied by policy: ...` to the model and are not executed
- Every tool decision (read-only allow, policy deny, user approve/deny, `auto` allow) appends one JSONL line to `~/.mini-agent/audit.jsonl` (controlled by `MINI_HOME`)

```json
{"ts":"2026-12-31T05:00:00+00:00","tool":"bash","call_id":"call_1","decision":"deny","reason":"policy_deny","arguments":{"command":"rm -rf build"},"session_id":"a1b2c3","workspace":"/repo","detail":"rm\\s+-rf"}
```

- Fields: `ts`, `tool`, `call_id`, `decision` (`allow` / `deny`), `reason` (`policy_deny` / `policy_allow` / `auto` / `auto_allow` / `user_approved` / `user_denied` / `readonly_tool` / `readonly_mode`), `arguments`, `session_id` (when sessions are enabled), `workspace`, and `detail` for policy hits
- `arguments` stores `content` / `old_string` / `new_string` as `<N chars>`; other strings are redacted then truncated to 200 chars
- Redaction rules: `api_key` / `token` / `secret` / `password` assignments (`=` or `:`), `Bearer <token>`, and `sk-<...>` become `***`. The same rules (`mini_ai.redact`) apply to HTTP error bodies, SSE `error` frames, `request failed` errors, renderer `AgentError`, and CLI errors. Model output and tool bodies are not globally redacted (to avoid corrupting code); review transcripts before sharing
- At 5 MB the log rotates `audit.jsonl.1 → .2 → .3` (3 backups, `MAX_AUDIT_BACKUPS = 3`) and the current file becomes `.1`; written with `0o600` permissions where supported
- `audit_log = false` disables auditing; `mini eval` never writes audit logs
- Audit write failures never block tool calls

## Skills, prompt templates, and project trust

User-level resources live in `~/.mini-agent/` (or `MINI_HOME`) and always load:

```
~/.mini-agent/
├── AGENTS.md
├── skills/<name>/SKILL.md
└── prompts/<name>.md
```

Project-level resources live in the workspace and **only load after the workspace is trusted**:

```
<workspace>/
├── AGENTS.md
├── .mcp.json
├── skills/<name>/SKILL.md
└── prompts/<name>.md
```

- `SKILL.md` supports `---` frontmatter (`name` / `description`); skills enter the system prompt as an index and the model can read their bodies
- Prompt templates support `$ARGUMENTS`, `$@`, `$1`..`$9`, `$$`; without arguments they are returned unchanged
- Trust is stored in `~/.mini-agent/trust.json`; interactive startup asks once when project resources (`AGENTS.md` / `skills` / `prompts` / `.mcp.json`) are found in an untrusted workspace; non-interactive runs ignore them with a hint
- Trust only grants permission to read project prompts/config; it is not a sandbox

## Sub-agents

The `agent` tool delegates a focused subtask to a sub-agent with an isolated context:

- Sub-agents use a separate `AgentHarness`, message history, and session file (`~/.mini-agent/sessions/subagents/*.jsonl`) and do not inherit parent messages
- `explore`: read-only tool set (`read` / `glob` / `grep`); `general`: full tool set plus `agent` itself while depth allows
- Defaults: max 8 turns per subtask (`SUBAGENT_MAX_TURNS`), max nesting depth 2 (`MAX_SUBAGENT_DEPTH`)
- `SubagentStarted` / `SubagentFinished` events notify the parent renderer
- Parent cancellation propagates to the subtask; only the final assistant message is returned as the summary

## MCP configuration

MCP servers can be declared under `[mcp_servers.<name>]` in `~/.mini-agent/config.toml` (see the example above); the legacy `~/.mini-agent/mcp.json` is also supported; project-level `<workspace>/.mcp.json` only loads after trust:

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
      "env": {"NODE_NO_WARNINGS": "1"},
      "timeout_seconds": 30
    }
  }
}
```

- Merge order: `~/.mini-agent/mcp.json` < `~/.mini-agent/config.toml [mcp_servers]` < `<workspace>/.mcp.json` (trusted); later entries override
- `timeout_seconds` controls each JSON-RPC request timeout, default 30 seconds
- Startup performs the `initialize` handshake and `tools/list`, wrapping each remote tool as `mcp__<server>__<tool>`; output over 20,000 chars keeps head and tail with `[N chars truncated]`, and `isError` is preserved
- Protocol: newline-delimited JSON-RPC 2.0 over standard-library `asyncio.create_subprocess_exec`; no official SDK
- A failed server logs a warning and is skipped without affecting other tools; `.mcp.json` parse failures or missing `mcpServers` log warnings; timeout/exit messages include the last few stderr lines
- `CodingSession.aclose()` terminates/kills subprocesses; `/mcp` shows connection status
- Known limitations (non-goals): no automatic reconnect, no MCP resources / prompts support

## Session tree

Session files are append-only JSONL; every v2 entry has `id`, `parent_id`, `kind`:

```jsonl
{"type":"meta","version":2,"id":"...","created_at":"...","model":"gpt-4o-mini","workspace":"..."}
{"type":"entry","id":"a1","parent_id":null,"kind":"message","ts":"...","payload":{"message":{...}}}
{"type":"entry","id":"b2","parent_id":"a1","kind":"message","ts":"...","payload":{"message":{...}}}
{"type":"entry","id":"c3","parent_id":"b2","kind":"compaction","ts":"...","payload":{"summary":"...","kept_count":2}}
```

- `kind`: `message` / `compaction` / `label` / `leaf` / `model_change`
- Replay follows the active path: `compaction` becomes "summary message + last `kept_count` messages"; `label` / `leaf` / `model_change` do not change messages
- The active leaf is always the last entry in the file; `/fork` appends a `leaf` entry pointing at an earlier node, so branches compact independently
- v1 session files are linked in memory and atomically rewritten as v2 on load
- Each entry is `flush + fsync`ed; loading tolerates a truncated last line and errors on middle corruption
- `repair_tool_history` fixes dangling tool_call / orphan result pairs on load and after interruption

## Context compaction

- Estimates tokens of `system prompt + tool schemas + history`; when it exceeds `context_limit × 0.8`, compaction runs before the request; `/compact` triggers it manually
- The split point accumulates from the newest message back to `keep_tokens` and never separates an assistant(tool_calls) from its tool results
- The summary request reuses the same provider; the result is placed at the start of history as a user summary message and a `compaction` entry is appended to the session tree
- A failed summary request only emits `AgentError` and does not end the conversation

## Evals

10 built-in tasks (`src/mini_coding/evals/tasks/*.toml`): fix off-by-one, create a config file, cross-file rename, fix tests so `python -m pytest` passes, add and use a function across files, grep/glob search and report, fix empty-input/zero boundary cases, remove an unused function, create a module from tests, and fix a cross-package import.

```bash
uv run mini eval                                  # rich table + summary
uv run mini eval --filter rename                  # filter by task id substring
uv run mini eval --json                           # JSON output for scripts
uv run mini eval --tasks ./my-tasks --timeout 120
uv run mini eval --save eval-baseline.json        # save results as a baseline
uv run mini eval --compare eval-baseline.json     # compare against a baseline (table)
uv run mini eval --json --compare eval-baseline.json  # comparison as JSON
```

Example output:

```
             mini-agent evals
┏━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━┳━━━━━━━━┳━━━━━━━┳━━━━━━━━━┓
┃ task               ┃ status ┃ turns ┃ tokens ┃ time  ┃ details ┃
┡━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━╇━━━━━━━━╇━━━━━━━╇━━━━━━━━━┩
│ fix-off-by-one     │ passed │     2 │   1234 │ 2.10s │ -       │
│ create-config      │ passed │     2 │    980 │ 1.80s │ -       │
│ rename-function    │ passed │     4 │   2210 │ 4.30s │ -       │
│ fix-failing-test   │ failed │     8 │   5012 │ 9.90s │ ...     │
└────────────────────┴────────┴───────┴────────┴───────┴─────────┘
3/4 passed  tokens=9436  time=18.10s
```

Real-model run (`deepseek-chat`, 2026-12-31, 10 built-in tasks):

| Task | Result | Turns | Tokens | Time |
| --- | --- | --- | --- | --- |
| `add-function-and-use` | passed | 5 | 6943 | 4.09s |
| `create-config` | passed | 2 | 2364 | 1.22s |
| `create-helper-module` | passed | 3 | 4051 | 2.99s |
| `fix-boundary-case` | passed | 7 | 13234 | 8.71s |
| `fix-failing-test` | passed | 5 | 6697 | 4.08s |
| `fix-import` | passed | 4 | 5227 | 2.82s |
| `fix-off-by-one` | passed | 4 | 5075 | 2.98s |
| `remove-unused-function` | passed | 5 | 6877 | 4.07s |
| `rename-function` | passed | 5 | 7186 | 4.76s |
| `search-and-report` | passed | 6 | 9526 | 5.53s |

10/10 passed, 67,180 tokens total, 41.25s. Results are saved in `docs/eval-baseline-deepseek-chat.json`; compare with `uv run mini eval --compare docs/eval-baseline-deepseek-chat.json`. Re-running the full eval needs a dev environment (with `pytest`, since `fix-failing-test` runs `python -m pytest`) and a working model configuration (env vars or `config.toml`).

Task file format:

```toml
[task]
id = "fix-off-by-one"
prompt = "Fix the off-by-one bug in math_utils.py so add(a, b) returns the sum of a and b."
max_turns = 6

[files]
"math_utils.py" = """
def add(a, b):
    return a + b + 1
"""

[[checks]]
type = "file_contains"
path = "math_utils.py"
text = "return a + b"

[[checks]]
type = "file_not_contains"
path = "math_utils.py"
text = "a + b + 1"

[[checks]]
type = "command_succeeds"
command = "python -m pytest -q"
```

- Check types: `file_exists`, `file_contains`, `file_not_contains`, `command_succeeds` (`python ...` is replaced with the current interpreter)
- Each task runs in an isolated temporary workspace, recording `turns`, `usage`, `duration_seconds`, `stop_reason`, and failed check details
- `--save` writes the same JSON array structure as `--json`; `--compare` reports `improved / regressed / same / new / missing` per task
- Exit codes: 0 when all pass, 1 when any fail, 2 for load/config errors or invalid baselines

## Doctor

`mini doctor` checks the local environment in one shot, handy after installing or when troubleshooting:

```bash
uv run mini doctor
uv run mini doctor --json
uv run mini doctor --config ./config.toml --cwd ./project
```

Example output:

```
ok python: 3.12.14 at /path/to/python
ok config: workspace=/home/user/project model=gpt-4o-mini
warn api_key: missing API key: set OPENAI_API_KEY or MINI_API_KEY
ok workspace: /home/user/project
ok trust: no trust confirmation needed
ok state: home=/home/user/.mini-agent sessions=5 audit=present
ok mcp: 0 server(s) configured
all checks passed
```

- Checks: `python` (>= 3.12), `config` (loading/validation), `api_key` (ok with a key or custom base URL, otherwise warn), `workspace` (exists and writable), `trust` (warn when project resources exist but the workspace is untrusted), `state` (`MINI_HOME` writable with session count / audit presence), `mcp` (number of configured servers)
- Returns exit code 1 when any check is `fail`; warnings alone return 0
- `--json` prints `{"ok": true/false, "checks": [{"name", "status", "detail"}]}` for scripting

## Development

```bash
uv sync
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q --cov --cov-report=term-missing
uv build
# or run the whole gate
make gate
```

Tests never access the network: provider tests build SSE via httpx `MockTransport`, loop and sub-agent tests use `FakeProvider`, MCP tests spawn a local temporary Python script as a server, and `tests/test_e2e.py` launches the real CLI subprocess against a local mock SSE server. `mypy` is strict over `src` and `tests`, and the coverage gate is 90%.

Optional pre-commit hooks (ruff/mypy on commit, pytest before push):

```bash
uv tool install pre-commit
pre-commit install
pre-commit install --hook-type pre-push
```

Security checks (also run by the CI `Security` workflow):

```bash
uvx bandit -q -r src
uv export --frozen --no-dev --no-hashes -o requirements-audit.txt
uvx pip-audit -r requirements-audit.txt
uvx --from actionlint-py actionlint .github/workflows/*.yml
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for collaboration conventions, [SECURITY.md](SECURITY.md) for security reporting, and [CHANGELOG.md](CHANGELOG.md) for release history.

## Release

Repository: <https://github.com/li202412/mini-agent>. This round only published the repository and prepared CI; tagging, GitHub Releases, and PyPI publishing were **not** executed. Manual steps:

1. Sync versions: `project.version` in `pyproject.toml` and `__version__` in `src/mini_agent/__init__.py`, then run `uv lock` (CI checks both match).
2. Update `CHANGELOG.md` and commit.
3. Configure PyPI trusted publishing: owner `li202412`, repo `mini-agent`, workflow `publish.yml`, environment `pypi`.
4. Tag and push: `git tag v0.6.0 && git push origin v0.6.0`.
5. Create a GitHub Release for the tag; `publish.yml` triggers only on `release: published` and verifies `pyproject.toml`, `__version__`, and the tag (without `v`) all match before building and publishing via PyPI trusted publishing.
6. After publishing, verify with `uv tool install mini-agent` and `mini --version`.

## Roadmap

- [x] Three-package layering with AgentHarness / CodingSession
- [x] Retries/backoff, error classification, usage accounting
- [x] System prompt with AGENTS.md, glob / grep tools
- [x] Tool approval hooks, diff previews, slash commands
- [x] Session tree, fork, labels, compaction entries, v1 migration
- [x] Skills, prompt templates, project trust
- [x] Sub-agent tool
- [x] MCP stdio client
- [x] Built-in evals and documentation
- [x] Parallel tool calls with ordered results
- [x] REPL steering and `/cancel`
- [x] `config.toml` configuration and unified MCP configuration
- [x] Eval expansion and baseline save / compare
- [x] Real-model evaluation records
- [x] Windows shell compatibility (PowerShell first, cmd fallback, UTF-8 and exit codes)
- [x] Command policy / allow list and audit log
- [x] REPL multiline input and persistent history
- [x] 10-task evals and release preparation (LICENSE, metadata, PyPI trusted publishing)
- [x] 0.5.0 quality hardening: trust/policy/audit/stream error boundaries, tool and compaction robustness, shared provider client and timeouts, MCP diagnostics and eval validation, session pruning
- [x] Engineering governance: CHANGELOG / CONTRIBUTING / SECURITY / issue and PR templates / Dependabot / coverage gate / wheel smoke
- [x] 0.6.0 hardening and release prep: atomic writes, shared redaction, MCP output limit, whole-file NUL detection, multi-backup audit log, history byte cap, config permission warning, `stream_options` fallback, sub-agent session pruning, `mini doctor`, `--config`, E2E tests, 90% coverage, security workflow, bilingual docs, public GitHub repository
- [ ] TUI / JSONL RPC / plugin system (explicit non-goals, revisit on demand)

## Layout

```
mini-agent/
├── src/
│   ├── mini_agent/            # zero-dependency kernel
│   │   ├── cancel.py          # cancel token
│   │   ├── events.py          # agent events (including sub-agent events)
│   │   ├── harness.py         # AgentHarness: messages/queues/cancel/subscribers/repair
│   │   ├── loop.py            # run_agent_loop: pure kernel loop + tool event forwarding
│   │   ├── messages.py        # message models and wire format
│   │   ├── provider.py        # provider protocol and ProviderError base
│   │   ├── provider_events.py # provider streaming events
│   │   ├── tool_history.py    # tool_call / tool_result pairing repair
│   │   ├── tools.py           # ToolContext / ToolRegistry / AgentTool
│   │   ├── usage.py           # Usage
│   │   └── session/           # session tree: entries / tree / memory / jsonl / storage
│   ├── mini_ai/               # model access layer
│   │   ├── errors.py          # ProviderError (status / retryable / retry_after)
│   │   ├── env.py             # environment variable readers
│   │   ├── http.py            # httpx client wrapper
│   │   ├── redact.py          # shared redaction rules (errors and audit)
│   │   ├── retry.py           # retry policy and cancellable backoff
│   │   ├── stream.py          # SSE stream parser
│   │   ├── openai_compatible.py  # OpenAI-compatible client (with stream_options fallback)
│   │   └── fake.py            # FakeProvider
│   └── mini_coding/           # coding application layer
│       ├── approvals.py       # approval policy / previews / before_tool_call
│       ├── cli.py             # entry point, REPL, eval / sessions / doctor subcommands
│       ├── commands.py        # slash command registry
│       ├── config.py          # Settings and precedence resolution
│       ├── config_file.py     # config.toml loading and validation
│       ├── context_window.py  # token estimation and compaction
│       ├── history.py         # REPL history persistence and readline sync
│       ├── mcp.py             # MCP stdio client and tool adapters
│       ├── paths.py           # sessions / sub-agents / user directories
│       ├── policy.py          # command policy matching and audit log
│       ├── render.py          # rich rendering
│       ├── resources.py       # skills / prompt templates
│       ├── session.py         # CodingSession wiring
│       ├── subagent.py        # sub-agent tool
│       ├── system_prompt.py   # system prompt assembly
│       ├── tools.py           # built-in coding tools
│       ├── trust.py           # project trust store
│       └── evals/             # evals: models / loader / runner / 10 built-in tasks
├── tests/                     # 367 pytest cases (including real CLI subprocess E2E)
│   ├── conftest.py            # autouse MINI_HOME isolation
│   ├── test_doctor.py         # mini doctor states and --json
│   └── test_e2e.py            # subprocess + local mock SSE server
├── docs/
│   ├── design.md              # design notes and trade-offs
│   └── eval-baseline-deepseek-chat.json  # deepseek-chat 10-task baseline
├── .github/
│   ├── CODEOWNERS
│   ├── ISSUE_TEMPLATE/        # bug_report.yml / feature_request.yml
│   ├── PULL_REQUEST_TEMPLATE.md
│   ├── dependabot.yml         # weekly uv and github-actions updates
│   └── workflows/
│       ├── ci.yml             # Ubuntu + Windows + macOS: version check / lint / format / mypy / pytest + coverage / build / wheel smoke / actionlint
│       ├── security.yml       # bandit / pip-audit / gitleaks (push, PR, weekly, manual)
│       └── publish.yml        # release: verify tag + pyproject + __version__, publish to PyPI
├── .pre-commit-config.yaml
├── CHANGELOG.md
├── CODE_OF_CONDUCT.md
├── CONTRIBUTING.md
├── SECURITY.md
├── Makefile                   # sync / fmt / lint / typecheck / test / cov / build / gate
├── .editorconfig
├── LICENSE                    # MIT
├── pyproject.toml
├── README.en.md               # English README
└── README.md
```
