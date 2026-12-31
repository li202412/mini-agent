# Contributing

Thanks for considering a contribution to mini-agent!

- Repository: <https://github.com/li202412/mini-agent>
- Issues: <https://github.com/li202412/mini-agent/issues>

## Requirements

- Python >= 3.12
- [uv](https://docs.astral.sh/uv/)

## Setup

```bash
uv sync
```

Optional local hooks (run `ruff`/`mypy` on commit and `pytest` on push):

```bash
uv tool install pre-commit
pre-commit install
pre-commit install --hook-type pre-push
```

## Quality gates

Run all of these before opening a pull request, or run `make gate`:

```bash
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q --cov --cov-report=term-missing
```

`mypy` is strict and checks both `src` and `tests`. Coverage must stay at or above 90%
(enforced by `fail_under` in `pyproject.toml`).

Quick environment check after installing:

```bash
uv run mini doctor
uv run mini doctor --json
```

## Security checks

The `Security` workflow runs on every pull request and weekly. Run the same checks locally
when changing dependencies or subprocess handling:

```bash
uvx bandit -q -r src
uv export --frozen --no-dev --no-hashes -o requirements-audit.txt
uvx pip-audit -r requirements-audit.txt
```

CI also lints workflow files with `uvx --from actionlint-py actionlint .github/workflows/*.yml`
and scans for committed secrets with gitleaks.

## Testing conventions

- Tests must not access the network. Use `httpx.MockTransport` for provider tests and `FakeProvider` for loop / session / eval tests.
- `tests/conftest.py` isolates `MINI_HOME` with an autouse fixture so tests never read or write the real `~/.mini-agent`.
- MCP tests spawn a local temporary Python script as a stdio server; keep new MCP tests self-contained in `tmp_path`.
- Keep runtime dependencies to `httpx` + `rich`; `mini_agent` must only import the standard library (guarded by `tests/test_architecture.py`).
- `tests/test_e2e.py` launches the real CLI in a subprocess against a local mock SSE server.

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

## Code of conduct

This project follows the [Contributor Covenant 2.1](CODE_OF_CONDUCT.md). Report unacceptable
behavior through the issue tracker.
