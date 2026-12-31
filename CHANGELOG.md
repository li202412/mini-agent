# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.0] - 2026-12-31

### Added

- `grep` tool now supports the documented optional `glob` filter (including `**/*.py` matching root files).
- `.mcp.json` now counts as a project resource that requires workspace trust before it is loaded.
- `mini sessions --prune [--keep N]` deletes old session files (default keeps the 20 newest).
- `request_timeout` config key and `MINI_REQUEST_TIMEOUT` environment variable (default 120s).
- Audit entries now include `call_id` and optional `session_id` for traceability.
- `AgentFinished.finish_reason` propagates the provider's final `finish_reason`; a warning is printed when a response is truncated (`finish_reason=length`).
- MCP config parse failures and invalid shapes are logged as warnings; MCP timeouts and failures include a short stderr tail.
- Eval loader validates duplicate task ids, empty `[[checks]]`, and seed file paths escaping the workspace.
- Saved 10-task DeepSeek baseline at `docs/eval-baseline-deepseek-chat.json`.
- Project governance files: `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, issue/PR templates, Dependabot config, and `.editorconfig`.
- Coverage gate (`pytest-cov`, `fail_under = 80`), mypy now checks `src` and `tests`, and CI runs a wheel installation smoke test.

### Changed

- Approving `bash` with `a` / `always` now remembers only that exact command instead of every future `bash` call; other tools still remember the tool name for the session.
- Audit log arguments are redacted (API keys, tokens, bearer tokens, `sk-*` secrets) and file bodies are stored as `<N chars>`; the log rotates at 5 MB to `audit.jsonl.1` and is written with `0o600` permissions where supported.
- `OpenAICompatibleProvider` reuses one `httpx.AsyncClient` across requests and exposes `aclose()`; sessions and eval runs close it on exit.
- Eval command checks use the same resolved platform shell as the `bash` tool (PowerShell on Windows, `/bin/sh` elsewhere).
- REPL: Ctrl-C/EOF during a continuation line cancels the pending input instead of submitting the partial text; `/exit` and `/quit` are no longer written to history.
- Tool hardening: `bash` keeps both head and tail of truncated output and kills the whole process tree on timeout/cancel; `read` streams files, detects binary content, and validates ranges before reading; `write` writes atomically via a temporary file.
- Compaction always keeps the newest message and summarizes earlier ones even when the newest message alone exceeds the keep budget.
- SSE streams now raise a non-retryable `ProviderError` when a chunk carries an `error` field.

### Fixed

- Documented `grep` `glob` parameter now matches the implementation.
- Project trust prompt mentions `.mcp.json`.
- `finish_reason` is no longer silently ignored by the agent loop.

## [0.4.0] - 2026-12-31

### Added

- Windows shell compatibility: `bash` prefers PowerShell (`pwsh`, then Windows PowerShell), falls back to `cmd.exe`, wraps commands with UTF-8 output and exit-code handling.
- Command policy (`[policy]` in `config.toml`) with `deny_commands` / `allow_commands` regexes and JSONL audit log.
- REPL multiline input with trailing backslash and persistent history (`/history`).
- Evals expanded to 10 built-in tasks with `--save` / `--compare` baselines.
- `LICENSE` (MIT), package metadata, and PyPI trusted publishing workflow.
