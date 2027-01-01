# minicoding agent instructions

minicoding is a small, readable Python coding agent. The goal is to keep the
core portable and the whole codebase learnable in one sitting.

## Architecture principles

```text
mini_coding  ->  mini_ai  ->  mini_agent
(application)    (models)     (pure kernel, standard library only)
```

- `mini_agent` owns messages, events, the provider protocol, the tool protocol,
  the agent loop, `AgentHarness`, and the append-only session tree. It must not
  import `httpx`, `rich`, `mini_ai`, or `mini_coding` (`tests/test_architecture.py`
  enforces this with AST checks).
- `mini_ai` translates provider protocols into `ProviderEvent`s and owns retry,
  pricing metadata, and redaction. It must not import `rich` or `mini_coding`.
- `mini_coding` is the only assembly point: `CodingSession` wires settings,
  tools, approvals, compaction, sub-agents, MCP, sandbox backends, and evals.
- The frontend consumes events; it never drives the loop directly.
- Prefer explicit dataclasses and small pure helpers over hidden framework magic.

## Commands

Run through `uv` so the project environment is used:

```bash
uv run ruff format .
uv run ruff check .
uv run mypy
uv run pytest -q --cov --cov-report=term-missing
make gate   # all of the above in order
```

## Testing expectations

- Add or update tests before expanding behaviour. Provider tests use
  `httpx.MockTransport`; loop, harness, and recovery tests use `FakeProvider` or
  scripted providers; CLI end-to-end tests live in `tests/test_e2e.py`.
- No network access in tests. Everything must be deterministic on Windows,
  macOS, and Linux (see `tests/conftest.py` for `MINI_HOME` isolation).
- Keep coverage at or above the 90% gate and keep `mypy --strict` clean for
  both `src` and `tests`.
- `tests/test_event_contract.py` pins event and message wire shapes; update it
  deliberately if a contract changes.
- `tests/test_eval_quality.py` requires every bundled eval task to fail at
  least one check on its seed workspace and to pass with its reference
  solution.

## Eval and baseline workflow

```bash
uv run mini eval                                 # needs a configured model
uv run mini eval --save docs/results/eval-baseline-deepseek-chat.json
uv run mini eval --compare docs/results/eval-baseline-deepseek-chat.json
```

When a task or the loop changes, re-run the real-model eval and update the
baseline together with the README table.

## Documentation expectations

- `docs/design.md` explains the goals, boundaries, and trade-offs; add a short
  section for each notable design change.
- Keep `README.md` and `README.en.md` in sync when user-facing behaviour changes.
- Record user-visible changes in `CHANGELOG.md` under the next version.
- Security-relevant changes (path boundaries, approvals, sandbox, redaction,
  audit logging) must also update `SECURITY.md` scope notes.

## Non-goals

Textual TUI, JSONL RPC, a dynamic extension system, OAuth/subscription login,
local inference backends, and plugin marketplaces are explicit non-goals. Do not
add them without revisiting that decision.
