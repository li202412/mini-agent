# Contributing

Thanks for considering a contribution to mini-agent.

## Requirements

- Python >= 3.12
- [uv](https://docs.astral.sh/uv/)

## Setup

```bash
uv sync
```

## Quality gates

Run all of these before opening a pull request:

```bash
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q --cov --cov-report=term-missing
```

`mypy` is strict and checks both `src` and `tests`. Coverage must stay at or above 80%.

## Testing conventions

- Tests must not access the network. Use `httpx.MockTransport` for provider tests and `FakeProvider` for loop / session / eval tests.
- `tests/conftest.py` isolates `MINI_HOME` with an autouse fixture so tests never read or write the real `~/.mini-agent`.
- MCP tests spawn a local temporary Python script as a stdio server; keep new MCP tests self-contained in `tmp_path`.
- Keep runtime dependencies to `httpx` + `rich`; `mini_agent` must only import the standard library (guarded by `tests/test_architecture.py`).

## Commit conventions

Use conventional commits, for example:

- `feat: ...` for user-visible features
- `fix: ...` for bug fixes
- `docs: ...` for documentation
- `chore: ...` for tooling, CI, and release work

## Pull request checklist

- [ ] All quality gates above pass.
- [ ] New behavior is covered by tests.
- [ ] `CHANGELOG.md` is updated for user-visible changes.
- [ ] No secrets, API keys, or personal paths are committed.
- [ ] Documentation (`README.md`, `docs/design.md`) is updated when behavior changes.

## Repository metadata

The project currently has no public repository URL configured, so `[project.urls]` in
`pyproject.toml` is intentionally omitted. Once a canonical repository URL is available,
add it to `pyproject.toml` and `SECURITY.md`.
