# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.12.2] - 2027-01-01

### Fixed

- README (zh/en) coverage badge and test-count claims synced to the current gate results (564 tests passing, 94.6% coverage).

### Changed

- **Project renamed to `minicoding`**: PyPI rejected `mini-agent` as too similar to the existing `agent-mini` project, so the distribution, GitHub repository (`li202412/minicoding`), docs and CLI branding (`mini --version` prints `minicoding 0.12.2`) are now unified under one name. Console scripts are `mini` and `minicoding`; the import packages stay `mini_agent` / `mini_ai` / `mini_coding`, and the `MINI_*` environment variable prefix is unchanged. The default state directory moves from `~/.mini-agent` to `~/.minicoding` (move the folder to keep your config/sessions). First PyPI release happens under the new name.

## [0.12.1] - 2027-01-01

### Added

- `minicoding` console script alias next to `mini`; package metadata now credits the maintainer (`li202412`).
- `publish.yml` uploads the built wheel/sdist to the GitHub Release assets; the PyPI publish step is gated on the repository variable `PYPI_PUBLISH_ENABLED` and skips with a notice until PyPI trusted publishing is configured (releases no longer show a failed run).
- Public roadmap issues #18-#27 (summary length budget, exact token estimate, Anthropic `cache_control`, thinking-block echo, SWE-bench Lite evals, session lock/export, MCP Streamable HTTP, file-tool sandbox boundary, stream resume semantics, cache pricing).

### Changed

- README (zh/en) documents installing from GitHub (`uv tool install git+https://github.com/li202412/minicoding.git`) until PyPI publishing is enabled, and the release workflow documents the `PYPI_PUBLISH_ENABLED` gate.

## [0.12.0] - 2027-01-01

### Added

- Native Anthropic Messages provider `AnthropicProvider` and `parse_anthropic_stream` in `mini_ai/anthropic.py` (no `anthropic` SDK dependency, `httpx` only): `tool_use`/`tool_result` content blocks, adjacent-role merging for strict alternation, `input_schema` tool conversion, streaming `text_delta`/`thinking_delta`/`input_json_delta` (`partial_json` accumulation, start `input` fallback, `signature_delta` ignored), `stop_reason` mapping (`max_tokens` → `length`, `tool_use` → `tool_calls`), and usage including `cache_read_input_tokens`/`cache_creation_input_tokens` in `input_tokens` so anchored context accounting is not under-counted. `cache_key` is accepted for protocol compatibility and ignored on Anthropic.
- Retries and error classification: retryable HTTP `529` and `overloaded_error`/`api_error`/`rate_limit_error` stream errors (only before any output is emitted), `Retry-After` support, shared HTTP client reuse/`aclose()`, secret redaction and `context_overflow` detection on `prompt is too long` errors (works with compact-and-retry overflow recovery).
- Provider selection settings: `Settings.provider` (`openai` default, `anthropic` native) and `max_output_tokens` (default `8192`); `config.toml` keys `provider` and `max_output_tokens`; env `MINI_PROVIDER`, `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` and `MINI_MAX_OUTPUT_TOKENS`; CLI `--provider {openai,anthropic}` on both `mini` and `mini eval` (plus `mini eval --model` / `--base-url`); `scripts/run_ablation.py --provider` and protocol-aware `build_provider_factory`. Anthropic defaults: base URL `https://api.anthropic.com` (root or `/anthropic` appends `/v1/messages`, `/v1` appends `/messages`), model `claude-sonnet-4-5`; reference prices and 200k context catalog entries for Claude models added to `mini_ai/pricing.py`.
- `mini doctor` reports `provider` and uses protocol-specific default base URL and API-key hints.
- Spec `docs/specs/0005-anthropic-provider.md`, `tests/test_anthropic.py` and an Anthropic subprocess E2E test in `tests/test_e2e.py` (550 tests total, 94.46% coverage; `mini_ai/anthropic.py` at 99.4% coverage).

### Changed

- Verified live through DeepSeek's Anthropic-compatible endpoint (`https://api.deepseek.com/anthropic`, model `deepseek-chat`): 17-task eval **17/17** (`docs/results/eval-anthropic-deepseek-chat.json`), 228,125 tokens, 101.89s, $0.0733 (long-session 24 turns, 12 compactions), vs OpenAI protocol **17/17** at 209,672 tokens, 94.19s, $0.0666 (19 turns, 8 compactions) — a single run, per-task variance in both directions. Official `api.anthropic.com` was not hit because no `ANTHROPIC_API_KEY` was configured locally; official Claude event shapes are covered by offline MockTransport tests.

## [0.11.0] - 2027-01-01

### Added

- `plan_compaction` (`mini_coding/context_window.py`) and `CodingSession._can_compact()`: compaction now only runs when it can reclaim meaningful content. Prefixes that contain only a previous summary, or less than `max(1, keep_tokens // 8)` of non-summary tokens, advance the split to the next safe tool-exchange boundary so more real messages are folded into the summary; when no such boundary exists compaction is skipped entirely, without emitting an orphan `CompactionStarted` or sending a summary request.
- `is_summary_message` / `summary_body` in `mini_agent/session/memory.py`; `render_transcript` renders a previous summary as a `## Previous summary` section without duplicating the pinned request or continuation notice; `SUMMARY_SYSTEM_PROMPT` and `summary_request` ask the summarizer to merge the previous summary with newer events and stay concise.
- `wide-context` ablation variant (`context_limit=8000`, intended for `--filter long-session`) in `scripts/run_ablation.py`.
- Spec `docs/specs/0004-compaction-progress-and-window.md`; new tests for compaction planning/progress thresholds, summary-only prefixes, transcript rendering and the session skip path (520 tests, 94.08% coverage).

### Fixed

- Compaction no longer re-summarizes a summary-only prefix (previously 16 of 19 compactions in a 4k long-session run rewrote the same summary, occasionally growing tokens and the summary itself) and no longer triggers on exchanges that reclaim less than an eighth of the keep budget at the cost of a full summary request.

### Changed

- Long-session ablation (`docs/results/ablation-long-session-deepseek.json`: baseline ×5 at 4k, wide-context ×5 at 8k, no-compaction ×3): baseline **5/5**, 19.6 turns, **8.0 compactions/run** (was 16.2), 73,445 tokens (was 98,851), 23.8s (was 36.9s), $0.0240/run (was $0.0352); wide-context **5/5**, 3.2 compactions/run, 103,951 tokens, 15.6s, $0.0303/run; no-compaction 3/3, 161,262 tokens, 12.6s, $0.0447/run. Against no-compaction, 4k saves 55% tokens / 46% cost at 1.9× time and 8k saves 36% tokens / 32% cost at 1.23× time.
- 17-task real-model baseline regenerated (`docs/results/eval-baseline-deepseek-chat.json`): **17/17**, 209,672 tokens, 94.19s, $0.0666 (long-session 19 turns, 70,500 tokens, 22.74s, $0.0230); the 0.10.1 figures (236,162 tokens, 116.12s, $0.0788) are superseded.

## [0.10.1] - 2027-01-01

### Added

- Compaction now pins the current user request verbatim (`[Current user request — preserved verbatim]`) and ends with a continuation notice; `summary_message` / `preserved_request_from` / `pinned_request` in `mini_agent/session/memory.py` and `mini_coding/context_window.py`, `CompactionResult.preserved_request`, and an optional `preserved_request` field on `compaction` entries (old sessions replay unchanged). Repeated compaction carries the previously pinned request forward.
- Summary requests are now a single rendered transcript message (`render_transcript` / `summary_request`) instead of replaying raw messages, so the summarizer can no longer continue the conversation or leak tool-call markup (e.g. DSML text) into the summary; `SUMMARY_SYSTEM_PROMPT` asks for Progress / Key facts / Remaining work sections and exact identifiers.
- Spec `docs/specs/0003-preserve-request-across-compaction.md`; new tests for pinned requests, repeated compaction, transcript rendering, summary-request shape and JSONL round-trip (513 tests, 94.05% coverage).

### Changed

- Long-session eval re-run (`docs/results/ablation-long-session-deepseek.json`, baseline ×5 vs no-compaction ×3): baseline **5/5** (was 2/3; unpatched behaviour re-ran 0/8 on 2027-01-01) at 19.2 turns, 16.2 compactions, 98,851 tokens, 36.9s, $0.0352/run vs no-compaction 3/3, 162,674 tokens, 15.6s, $0.0453/run. Tokens drop ~1/1.65 and cost per run ~1/1.29, but the 4000-token window now compacts nearly every turn and makes the run 2.4× slower than no-compaction; the earlier 1/5.6 and 1/5.1 claims are superseded.
- 17-task real-model baseline regenerated (`docs/results/eval-baseline-deepseek-chat.json`): **17/17** passed, 97 turns, 236,162 tokens, 116.12s, $0.0788 (long-session task 18 turns, 94,556 tokens, 35.60s, $0.0340; the other 16 tasks unchanged in aggregate).

## [0.10.0] - 2027-01-01

### Added

- Task-level eval session settings: `EvalTask.compaction_enabled` / `context_limit` / `compact_threshold` from TOML `[task]`, resolved as `EvalOptions` > task > default; `EvalOptions.compaction_enabled` is now `bool | None`.
- `EvalResult.compactions` (count of `CompactionFinished` events) is serialized to eval JSON with backward-compatible loading (missing = 0); ablations report `mean_compactions` in tables and JSON.
- New behaviour-checked task `long-session-compaction` (17 tasks total, 7 harder ones): eight ~5KB log parts read one per turn, matching ids written to `out_N.txt`; task-level `context_limit=4000` triggers mid-loop compaction at the default 0.8 threshold; offline reference solution asserts `compactions >= 1`.
- Long-session evidence (`docs/results/ablation-long-session-deepseek.json`, 3 repeats each): baseline 2/3 passed with mean 3.3 compactions, 28,307 tokens, 10.7s, $0.0260 vs no-compaction 3/3, 157,459 tokens, 14.9s, $0.1314 (tokens ~1/5.6, cost ~1/5.1). Full 17-task baseline: 16/17, 80 turns, 145,844 tokens, 74.88s, $0.0452; the failure was `long-session-compaction` stopping early after one compaction. Known limitation recorded: the summary prompt can lose task details across compaction.
- Final-turn wrap-up (spec: `docs/specs/0001-final-turn-wrap-up.md`): `AgentHarnessConfig.wrap_up_final_turn` (kernel default on), `Settings` / `config.toml` `wrap_up_final_turn`, `EvalOptions.wrap_up_final_turn`, `Variant.wrap_up_final_turn`. On the final allowed turn the loop sends `tools=[]` and appends a final-turn notice to the system prompt so the model summarises and ends with `completed` instead of exhausting `max_turns`; ignored tool calls keep the old safe behaviour.
- `EvalOptions.max_turns` / `Variant.max_turns` budget override and ablation variants `no-wrap-up`, `tight-wrap-up`, `tight-no-wrap-up`.
- Real evidence: default 16-task run with wrap-up scored 16/16 (76 turns, 136,581 tokens, 74.80s, $0.0425); `docs/results/ablation-wrap-up-deepseek.json` (normal budget: baseline 48/48 vs no-wrap-up 16/16, both 100%); `docs/results/ablation-wrapup-stress-deepseek.json` (`max_turns=3`: tight-wrap-up 6/16 vs tight-no-wrap-up 4/16, all `max_turns` failures removed, tokens −19.5%). Regenerated `docs/results/eval-baseline-deepseek-chat.json`.

## [0.9.0] - 2027-01-01

### Added

- Evals now execute through `CodingSession` (`load_resources=False`, `enable_mcp=False`) instead of a bare `AgentHarness`, so tasks exercise the same tool assembly, approval policy, compaction and overflow recovery as the CLI; `CodingSession.create` gains `load_resources` and `enable_mcp` flags and `run_task`/`run_eval` accept `EvalOptions`.
- Ablation and repeatability runner: `mini_coding/evals/ablation.py` (`Variant`, `run_ablation`, `summarize_variant`, report/JSON renderers) plus `scripts/run_ablation.py` with built-in variants `baseline`, `no-compaction`, `aggressive-compaction`, `sequential-tools`, `reasoner` and `name[:repeats]` syntax; `tests/test_ablation.py`.
- Three more behaviour-checked tasks: `fix-config-precedence`, `fix-retry-boundary` and `parallel-independent-checks` (16 tasks total, 6 harder tasks with offline `FakeProvider` reference solutions; the parallel task asserts three 1.5s calls finish in under 4s).
- Mid-loop compaction: kernel `before_turn` hook in `run_agent_loop`/`AgentHarnessConfig` and `CodingSession._before_turn` compact between tool turns from turn 2 using anchored usage; compaction summary usage is merged into the next `TurnFinished`. Fixed `safe_split_index` so a split can never orphan parallel tool results from their tool call (previously caused HTTP 400 on summary/continuation requests), with regression tests.
- Real ablation baselines: `docs/results/ablation-deepseek-chat.json` (16 tasks: baseline 47/48 = 97.9% ±2.9pp over 3 repeats; `aggressive-compaction` with `context_limit=200` drops to 11/16 = 68.8% at +44% tokens and +183% time; `no-compaction` 15/16; `sequential-tools` 15/16; `reasoner` 14/16 at ~2.7× per-run cost; all failures `max_turns`) and `docs/results/ablation-parallel-deepseek.json` (parallel 4.29s vs sequential 7.89s on the parallel task).
- Manual `Real-model evals` workflow (`.github/workflows/eval-real.yml`): `workflow_dispatch` for eval or ablation, skips with a notice when `DEEPSEEK_API_KEY` is not configured, uploads result artifacts.
- Regenerated 16-task `docs/results/eval-baseline-deepseek-chat.json` (15/16 passed, 152,019 tokens, 101.01s, $0.0469; the failure is `max_turns`).
- `tests/test_docker_integration.py`: opt-in real-container tests (skipped unless `MINI_TEST_DOCKER=1`; override the image with `MINI_TEST_DOCKER_IMAGE`) covering workspace writes, cgroup limits, network isolation, exit-code propagation, and timeout/cancel container cleanup.
- README/README.en Docker sandbox verification record and `docs/design.md` notes from a real Docker 29.8.0 run, including the default `python:3.12-alpine` image (pulled through a registry mirror after direct Docker Hub access timed out; `Python 3.12.16`): 4 integration tests in 6.21s, cgroup v2 limits, loopback-only network, timeout/cancel reaping with no leftovers, and a real deepseek-chat task running `python hello.py` inside the container.

## [0.8.0] - 2026-12-31

### Added

- **Docker sandbox execution backend** (`mini_coding/sandbox.py`): `bash` commands can run inside a throwaway container (`--rm`, `--network none`, `--memory 512m`, `--cpus 1`, `--pids-limit 256`, `--security-opt no-new-privileges`, workspace mounted at `/workspace`). Configure with `sandbox = "local" | "docker"` and `sandbox_image` in `config.toml`, `MINI_SANDBOX`, or `--sandbox` on the CLI; timeout and cancellation run `docker kill`; sub-agents inherit the setting; `mini doctor` adds a `sandbox` check.
- **Provider-anchored context accounting**: `ContextAnchor` / `anchored_context_tokens()` let `CodingSession` anchor the next request size to the latest successful `usage.input_tokens` and estimate only messages after that assistant message, falling back to the character estimate when no valid anchor exists; the anchor is invalidated on model change, compaction, session switch, and fork.
- **Context overflow recovery**: OpenAI-compatible HTTP 400/413 bodies matching context-length markers raise `ProviderError(kind="context_overflow")`; `AgentError` carries the kind; `CodingSession.prompt()` forces one compaction and retries on the same history through the new `AgentHarness.continue_loop()` (no duplicate user message), surfacing a clear error when compaction cannot recover.
- **Response timing**: `ResponseTiming(time_to_first_output_ms, total_duration_ms)` is attached to each `AssistantMessage`, persisted in JSONL as an optional field, and rendered as `ttft=` and `speed=` on the usage line.
- **Token pricing and cost**: `mini_ai/pricing.py` ships approximate list prices and context limits for a few common models, with `[pricing."<model>"]` overrides in `config.toml`; eval results carry `cost_usd` (report column, JSON, backward-compatible loader) and the terminal renderer shows `cost=$...` when a model is known. `context_limit` now defaults to the catalog limit for known models.
- **Prompt cache affinity**: `ModelProvider.stream(..., cache_key=None)` and `AgentHarnessConfig.cache_key`; the OpenAI-compatible provider sends `prompt_cache_key` (clamped to 64 chars); `CodingSession` passes the durable session id while compaction summaries and sub-agents omit it.
- **Errors name their cause**: transport failures read `request failed (ConnectError): ...`, HTTP errors include the reason phrase, stream errors include the provider error code, and `ProviderError` gains a `kind` attribute.
- Root `AGENTS.md` describing architecture boundaries, gates, and documentation expectations; new test suites `test_sandbox.py`, `test_context_recovery.py`, `test_observability.py`, and the event/message wire contract in `test_event_contract.py`; test count 461.

### Fixed

- Eval `command_succeeds` checks that time out now terminate the whole subprocess tree (`taskkill /T` on Windows, process group elsewhere) and run in a new POSIX session, so temporary workspaces are released reliably on Windows (fixes the intermittent `WinError 32` cleanup failure seen on the Python 3.13 runner).

### Changed

- CI keeps the required `test (os)` job names stable for the repository ruleset and adds a `test-py313` job covering Python 3.13 on Ubuntu, Windows, and macOS.
- `BashTool` now delegates process execution to an `ExecBackend` (`LocalBackend` by default); shell selection helpers moved to `mini_coding/sandbox.py` and remain re-exported from `mini_coding.tools`.
- `mini doctor` check order is now `python`, `config`, `api_key`, `sandbox`, `workspace`, `trust`, `state`, `mcp`.

## [0.7.0] - 2026-12-31

### Added

- Three harder, multi-file eval tasks with behaviour-level checks: `fix-cache-expiry` (TTL boundary root cause across `cache.py` / `expiry.py`), `add-upper-flag` (add `-u/--upper` to an argparse CLI without changing defaults), and `break-import-cycle` (break a `models.py` ↔ `serializer.py` cycle while keeping public behaviour). Built-in tasks: 13.
- `mini_coding.evals.check_workspace(workspace, checks)` public helper to evaluate checks directly without a model run.
- `tests/test_eval_quality.py`: meta-tests that every bundled task fails at least one check on its seed workspace and that each new hard task is solved end-to-end by a scripted `FakeProvider` reference solution (offline).
- `tests/test_path_safety.py`: symlink escape regression tests for `read` / `write` / `edit` / `glob` / `grep` plus a platform-independent containment test for `_iter_files`.
- `scripts/render_demo.py` and `docs/demo.svg`: reproducible terminal demo driven by the real CLI against a local mock model (no network).
- CI matrix now covers Python 3.12 and 3.13 on Ubuntu, Windows, and macOS (verified locally: 387 passed, 9 skipped on 3.13).

### Fixed

- `grep` no longer reads files that live inside the workspace as symlinks pointing outside of it; `_iter_files` resolves every walked entry and drops anything escaping the workspace root.

### Changed

- Regenerated `docs/results/eval-baseline-deepseek-chat.json` on the 13-task suite: `deepseek-chat` scored 12/13 (63 turns, 103,151 tokens, 58.59s); the single failure was `fix-boundary-case`, whose checks actually passed but the agent did not finish within `max_turns` (`stop_reason=max_turns`), documenting a real "fixed it but would not stop" behaviour.
- README redesign: badges, top-level verifiable metrics table, collapsible feature list, design-trades summary, explicit real-model evaluation table (including the failure), reproducible demo, and clarified release steps. `README.en.md` mirrors the same structure.
- `SECURITY.md` scope notes now describe symlink containment for workspace tools; supported version moves to 0.7.x.
- `docs/design.md` adds a quick index of the core decisions for interview / review walkthroughs and a 0.7.0 section.

## [0.6.0] - 2026-12-31

### Added

- `mini doctor [--config PATH] [--cwd PATH] [--json]` subcommand checking Python version, config loading, API key, workspace writability, project trust, state directory, and configured MCP servers (exit code 1 on failures, 0 otherwise).
- `--config PATH` flag for the main CLI and `mini eval` to point at an explicit `config.toml`.
- `tests/test_e2e.py`: real CLI subprocess tests against a local mock SSE server (one-shot prompt, `--version`, missing API key, `sessions --prune`).
- Shared `mini_ai.redact` module; HTTP errors, SSE `error` frames, `request failed` errors, renderer `AgentError` output, and CLI errors are redacted consistently.
- MCP tool output limit (`MAX_MCP_OUTPUT_CHARS = 20_000`) keeping head and tail with a truncation marker.
- `mini eval` / provider fallback: when an endpoint rejects `stream_options` with HTTP 400/422, the request is retried once without `stream_options`.
- `mini sessions --prune` now also prunes `sessions/subagents/*.jsonl`.
- Audit log rotation keeps up to 3 backups (`audit.jsonl.1`..`.3`); REPL history has a 256 KB size cap in addition to the 500-entry cap.
- POSIX warning when `config.toml` is readable by other users (`chmod 600` hint).
- Community and governance files: `CODE_OF_CONDUCT.md`, `.github/CODEOWNERS`, `.pre-commit-config.yaml`, `Makefile` (`make gate`), and a `Security` workflow (bandit, pip-audit, gitleaks) plus workflow linting with actionlint.
- `README.en.md` (English README) with language links, `[project.urls]` metadata, macOS CI matrix, and version consistency checks across `pyproject.toml`, `__version__`, and release tags.
- `mini_agent.redact`-based redaction coverage, doctor, `--config`, E2E, MCP timeout/stderr summary tests; test count 367 and coverage gate raised to 90%.

### Changed

- Atomic writes unified through `paths.atomic_write_text` for `edit`, REPL history, eval `--save`, eval seed files, and session headers; failures clean up temp files and leave existing files untouched.
- `read` now detects NUL bytes across the whole streamed file, not only the first 8 KB.
- MCP output, tool errors, and SSE streams are bounded and redacted at error boundaries; model/tool content itself is not globally redacted.
- `mini eval` and main CLI accept `--config`; `mini doctor` is listed in the CLI epilog.
- CI matrix adds `macos-latest`, explicit wheel path resolution in the wheel smoke test, actionlint workflow linting, and release version verification for `pyproject.toml` + `__version__` + tag.

### Fixed

- `EditTool` no longer leaves partially written files on failure.
- Redaction no longer depends on `mini_coding` from `mini_ai` (architecture boundary preserved).
- Session pruning now covers sub-agent sessions and no longer leaks them.
- Config permission warning and audit rotation no longer leave single-backup gaps.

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
- Saved 10-task DeepSeek baseline at `docs/results/eval-baseline-deepseek-chat.json`.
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

## [0.3.0] - 2026-12-31

### Added

- `config.toml` settings layer with CLI > environment > file > defaults precedence and unified `[mcp_servers]` configuration.
- REPL steering input during a running prompt and `/cancel` to abort the current run.
- Parallel tool execution with ordered result collection (`--no-parallel-tools` / `MINI_PARALLEL_TOOLS` to disable).
- Eval baseline save (`--save`) and comparison (`--compare`, table and JSON output).
- Real-model evaluation records and 7-task eval expansion.

### Changed

- Refreshed documentation and bumped the package version to 0.3.0.
- API key validation rejects whitespace and non-ASCII characters; environment values are trimmed.

## [0.2.0] - 2026-12-31

### Added

- Evaluation runner with TOML tasks, seed files, and file/command checks.
- MCP stdio client (JSON-RPC 2.0 over newline-delimited stdio) with `mcp__<server>__<tool>` adapters.
- Sub-agent tool (`agent`) with isolated context, depth limit, and event forwarding.
- Skills (`SKILL.md`), prompt templates, and workspace trust store.
- Parent-id session tree with fork, labels, compaction entries, and v1 migration.
- Tool approval hooks, unified diff previews, and slash commands.
- Provider retry, error classification (`status` / `retryable` / `retry_after`), and usage accounting.

### Changed

- Split the project into `mini_agent`, `mini_ai`, and `mini_coding` packages with `AgentHarness` and `CodingSession`.

## [0.1.0] - 2026-12-31

### Added

- Initial minicoding baseline: provider-neutral message/event model, streaming agent loop, tool registry, and built-in file/shell tools.
- Context compaction with a token budget.
- OpenAI-compatible streaming client and deterministic `FakeProvider` for tests.
