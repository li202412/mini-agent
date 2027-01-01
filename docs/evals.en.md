# Evals and measured results

This file collects every real-model measurement for the project: the 17-task baseline, long-session compaction ablations, the Anthropic native protocol comparison, wrap-up and parallel-tool ablations, and the real Docker sandbox verification. Raw JSON files live in [`results/`](results/); the Chinese version is [evals.md](evals.md). The methodology (CodingSession-based runs, variant × repeat ablations, mean ± variance) is documented in [design.md](design.md).

## Docker sandbox verification

Verified on 2026-12-31 against a real Docker 29.8.0 (Linux engine) daemon. Direct Docker Hub access timed out on this machine, so the default image was pulled through a registry mirror (`docker.m.daocloud.io/library/python:3.12-alpine`) and tagged locally as `python:3.12-alpine` (same upstream image, digest `sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc`, `Python 3.12.16`).

| Check | Measured result |
| --- | --- |
| Default-image integration tests | `MINI_TEST_DOCKER=1 uv run pytest -q tests/test_docker_integration.py` → **4 passed in 6.21s** |
| Writing the workspace from the container | `printf data > inside.txt` succeeded; the host read `data` from the workspace |
| Resource limits | cgroup v2: `memory.max=536870912` (512m), `pids.max=256`, `cpu.max=100000 100000` (1 CPU) |
| Network isolation | `/sys/class/net` lists only `lo`; `socket.connect(("1.1.1.1", 53))` raises `OSError` |
| Exit code propagation | `exit 7` → `exit_code=7` |
| Timeout / cancel cleanup | `sleep 30` with `timeout=2` reaped in 2.7s; cancelled run reaped in 2.0s; no `mini-sandbox-*` left in `docker ps -a` |
| `mini doctor` | `sandbox: ok docker image=python:3.12-alpine` |
| Real model + default image | deepseek-chat in 3 turns: `write hello.py` (host) → `python hello.py` inside the container → output `hello from python sandbox`, with TTFT/speed/cost rendered normally and no leftover containers |

Reproduce:

```bash
MINI_TEST_DOCKER=1 uv run pytest -q tests/test_docker_integration.py
# 4 passed in 6.21s (default python:3.12-alpine; override with MINI_TEST_DOCKER_IMAGE)
```

Note: the limit, timeout/cancel and exit-code probes were also cross-checked on a local `mcr.microsoft.com/dotnet/runtime:10.0` (Ubuntu 24.04) image with identical results.

## Evals

17 built-in tasks (`src/mini_coding/evals/tasks/*.toml`). The 10 core tasks cover: fix off-by-one, create a config file, cross-file rename, fix tests so `python -m pytest` passes, add and use a function across files, grep/glob search and report, fix empty-input/zero boundary cases, remove an unused function, create a module from tests, and fix a cross-package import. Seven harder multi-file/behaviour tasks use behaviour-level checks only:

| Hard task | What it exercises | Behaviour-level checks |
| --- | --- | --- |
| `fix-cache-expiry` | Root-cause a TTL boundary bug across `cache.py` / `expiry.py` | `python -m pytest -q` green and the wrong comparison is gone |
| `add-upper-flag` | Add `-u / --upper` to an argparse CLI without changing defaults | test suite + `python -m app hello --upper` prints `HELLO` |
| `break-import-cycle` | Break a `models.py` ↔ `serializer.py` cycle keeping public behaviour | test suite + `python demo.py` exits cleanly |
| `fix-config-precedence` | Root-cause config precedence defaults < file_values < env across files | pytest + runtime precedence assertion |
| `fix-retry-boundary` | 1-based `attempt >= max_attempts` retry boundary | pytest + runtime assertions |
| `parallel-independent-checks` | Three 1.5s bash calls in one parallel turn, then summarise | `result.txt` order check (duration used by the parallel/sequential ablation) |
| `long-session-compaction` | Read eight log parts one per turn and write matching ids to `out_N.txt`; task-level `context_limit=4000` triggers mid-loop compaction at the default threshold | Per-file `out_N.txt` content check (progress on disk) |

The suite carries its own quality constraints (`tests/test_eval_quality.py`): every bundled task **must fail at least one check on its seed workspace**, so trivial tasks cannot inflate the pass rate; each of the seven hard tasks ships a scripted `FakeProvider` reference solution that runs the full `CodingSession` path offline; the parallel task's reference solution also asserts the three 1.5s calls finish within 4s, and the long-session task's solution asserts `compactions >= 1`.

```bash
uv run mini eval                                  # rich table + summary
uv run mini eval --filter rename                  # filter by task id substring
uv run mini eval --json                           # JSON output for scripts
uv run mini eval --tasks ./my-tasks --timeout 120
uv run mini eval --save eval-baseline.json        # save results as a baseline
uv run mini eval --compare eval-baseline.json     # compare against a baseline (table)
uv run mini eval --json --compare eval-baseline.json  # comparison as JSON
```

Example output (illustrative, not a real run):

```
             minicoding evals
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

Real-model run (`deepseek-chat`, 2027-01-01, 17 tasks, final-turn wrap-up enabled, baseline in `results/eval-baseline-deepseek-chat.json`):

| Task | Result | Turns | Tokens | Time | Cost |
| --- | --- | --- | --- | --- | --- |
| `add-function-and-use` | passed | 5 | 7855 | 3.42s | $0.0025 |
| `add-upper-flag` | passed | 5 | 9155 | 3.73s | $0.0029 |
| `break-import-cycle` | passed | 5 | 9718 | 4.69s | $0.0031 |
| `create-config` | passed | 3 | 4172 | 1.37s | $0.0012 |
| `create-helper-module` | passed | 5 | 7858 | 3.81s | $0.0024 |
| `fix-boundary-case` | passed | 5 | 10191 | 5.52s | $0.0031 |
| `fix-cache-expiry` | passed | 7 | 18244 | 10.97s | $0.0062 |
| `fix-config-precedence` | passed | 5 | 8832 | 3.81s | $0.0027 |
| `fix-failing-test` | passed | 8 | 16766 | 10.28s | $0.0051 |
| `fix-import` | passed | 4 | 5785 | 2.67s | $0.0017 |
| `fix-off-by-one` | passed | 3 | 4196 | 1.34s | $0.0013 |
| `fix-retry-boundary` | passed | 5 | 8400 | 4.01s | $0.0025 |
| `long-session-compaction` | passed | 19 | 70500 | 22.74s | $0.0230 |
| `parallel-independent-checks` | passed | 3 | 4578 | 3.83s | $0.0014 |
| `remove-unused-function` | passed | 6 | 11147 | 5.68s | $0.0035 |
| `rename-function` | passed | 5 | 8040 | 4.12s | $0.0025 |
| `search-and-report` | passed | 3 | 4235 | 2.22s | $0.0013 |

**17/17 passed**, 209672 tokens total, 94.19s, **$0.0666** (0.10.1: 236162 tokens, 116.12s, $0.0788). `long-session-compaction` took 19 turns, 70500 tokens, 22.74s, $0.0230 (0.10.1: 18 turns, 94556 tokens, 35.60s, $0.0340); the other 16 tasks total 139172 tokens, 71.45s, $0.0436, in line with the 0.10.1 other-16 totals (141606 tokens, 80.52s, $0.0448; run-to-run variance). In 0.10.0 the task stopped early after one compaction (16/17); the fixes are in 0003 and the section below.

### Long-session mid-loop compaction

`long-session-compaction` runs with task-level `context_limit=4000` and the **default threshold 0.8**; five `baseline` runs, five `wide-context` runs (`context_limit=8000`) and three `no-compaction` runs (`--filter long-session --variants "baseline:5,wide-context:5,no-compaction:3"`, results in `results/ablation-long-session-deepseek.json`, specs in [`0004`](specs/0004-compaction-progress-and-window.md), [`0003`](specs/0003-preserve-request-across-compaction.md) and [`0002`](specs/0002-long-session-mid-loop-compaction.md)):

| Variant | Passed | Mean turns | Mean compactions | Mean tokens | Mean time | Cost per run |
| --- | --- | --- | --- | --- | --- | --- |
| `baseline` (4k window, 5 runs) | **5/5** | 19.6 | **8.0** | **73445** | 23.8s | **$0.0240** |
| `wide-context` (8k window, 5 runs) | **5/5** | 18.6 | **3.2** | **103951** | 15.6s | **$0.0303** |
| `no-compaction` (off, 3 runs) | 3/3 | 19.0 | 0.0 | **161262** | 12.6s | **$0.0447** |

- **Most of 0.10.1's 16.2 compactions/run were no-ops**: diagnostics showed 16 of 19 compactions had `removed=1` — the prefix contained only the previous summary message, because `safe_split_index` kept the split after the summary to preserve the newest tool exchange. Every turn rewrote the summary, occasionally growing tokens (`1774→1793`) and the summary itself (571→744 tokens) while still re-triggering; another split folded only a ~40-token write exchange into a large summary at the cost of a full summary request.
- **Three changes** (spec 0004): (1) `plan_compaction` requires the prefix to contain real messages that reclaim at least `max(1, keep_tokens // 8)` tokens; otherwise it advances the split to the next safe tool-exchange boundary so more real exchanges are folded into the summary, and returns `None` when no such boundary exists (no pointless compaction); (2) `render_transcript` renders a previous summary as `## Previous summary` (without duplicating the pinned request or continuation notice), and the summary prompt asks to merge the previous summary, stay under 200 words and drop superseded details; (3) `CodingSession._can_compact()` gates the pre-prompt, mid-loop and overflow-recovery checks so skipped compactions emit no orphan `CompactionStarted` and no summary request.
- **Gains and costs, recorded honestly**: 4k baseline passes 5/5 with 8.0 compactions/run (−51%), 73445 tokens (−26% vs 0.10.1; −55% vs no-compaction), $0.0240/run (−46% vs no-compaction) and 23.8s (still 1.9× no-compaction, since each summary is a separate LLM request). The 8k `wide-context` variant passes 5/5 with 3.2 compactions/run, 103951 tokens (−36% vs no-compaction), $0.0303/run (−32%) and 15.6s (1.23×): at a window closer to real proportions it recovers the cost/time advantage; 4k saves more tokens/cost but pays latency, while 8k is faster but keeps more verbatim context.
- **Known limitations**: summaries still measure ~420–700 tokens (the 200-word target is not reliably met), and the 4k window still compacts fairly often. The old 0.10.0/0.10.1 long-session numbers are superseded by these results.

### Anthropic native protocol comparison (0.12.0)

The same `deepseek-chat` model run on the same 17 tasks over OpenAI Chat Completions vs Anthropic Messages (`mini eval --provider anthropic --base-url https://api.deepseek.com/anthropic --model deepseek-chat --timeout 180 --save results/eval-anthropic-deepseek-chat.json`, spec [`0005`](specs/0005-anthropic-provider.md)):

| Protocol | Passed | Total tokens (input / output) | Total time | Total cost (reference price) | long-session turns / compactions |
| --- | --- | --- | --- | --- | --- |
| OpenAI Chat Completions (`https://api.deepseek.com/v1`) | 17/17 | 209,672 (197,680 / 11,992) | 94.19s | $0.0666 | 19 turns / 8 compactions |
| Anthropic Messages (`https://api.deepseek.com/anthropic`) | **17/17** | 228,125 (213,987 / 14,138, +8.8%) | 101.89s (+8.2%) | $0.0733 | 24 turns / 12 compactions |

- **Takeaway**: the same model passes 17/17 over native Anthropic Messages (including mid-loop compaction and parallel tool tasks). Aggregate tokens/time differ by ~8%, but per-task changes point in both directions (e.g. `fix-cache-expiry` drops from 18.2k to 13.1k), consistent with single-run model variance rather than a protocol advantage or regression; multi-repeat ablations would be needed for a stronger claim.
- **Verification scope**: no official `ANTHROPIC_API_KEY` was configured here, so `api.anthropic.com` itself was not hit. Offline tests pin official Claude event shapes (`thinking`/`signature`/`input_json_delta`/`stop_reason`/`usage`) via `httpx.MockTransport`; live verification uses DeepSeek's Anthropic-compatible endpoint plus a subprocess E2E test for the CLI tool loop.
- **Protocol details**: `tool_use`/`tool_result` blocks with adjacent-role merging for strict alternation, `partial_json` accumulation until block stop, `max_tokens` mapped to `length` (triggering the terminal truncation warning), retryable `529` overloaded responses, and `prompt is too long` classified as `context_overflow` for compact-and-retry recovery; `cache_key` is ignored on Anthropic.

### Ablations and stability

**Final-turn wrap-up (now enabled by default)**: normal budget first, then a 3-turn budget stress. See `results/ablation-wrap-up-deepseek.json` and `results/ablation-wrapup-stress-deepseek.json`; spec in [`specs/0001-final-turn-wrap-up.md`](specs/0001-final-turn-wrap-up.md).

| Scenario | Variant | Passed | Mean turns | Mean tokens | Mean time | Total cost |
| --- | --- | --- | --- | --- | --- | --- |
| Normal budget | `baseline` (wrap-up on, 3 repeats) | 48/48 (100% ±0.0pp) | 4.9 | 8915 | 5.1s | $0.1337 |
| Normal budget | `no-wrap-up` (wrap-up off) | 16/16 (100%) | 4.9 | 8747 | 5.0s | $0.0436 |
| Budget stress `max_turns=3` | `tight-wrap-up` (wrap-up on) | **6/16 (37.5%)** | 2.9 | 3570 | 2.3s | $0.0189 |
| Budget stress `max_turns=3` | `tight-no-wrap-up` (wrap-up off) | **4/16 (25.0%)** | 2.9 | 4436 | 2.4s | $0.0222 |

- **Normal budget**: both variants pass 100% — no task exhausted its turns this run, so there is no difference to measure and no regression (+2% tokens is noise).
- **Tight budget shows the benefit**: with a 3-turn cap, wrap-up scores 6/16 vs 4/16 (+12.5pp); failures with wrap-up contain no `stop_reason=max_turns` (they become ordinary failed checks), while all 8 failures without wrap-up are `max_turns`; tokens are −19.5% and cost −15% because the final turn no longer issues useless tool calls.
- **Conclusion**: wrap-up only acts when the turn budget actually binds, so it stays on by default: "fixed it but would not stop" becomes a normal summary and clean finish, with no harm to normal budgets.

**0.9.0 baseline ablation (before wrap-up, 16 tasks × 5 variants, `--concurrency 4`; results in `results/ablation-deepseek-chat.json`)**:

| Variant | Runs | Passed | Mean turns | Mean tokens | Mean time | Total cost |
| --- | --- | --- | --- | --- | --- | --- |
| `baseline` (3 repeats) | 48 | 47/48 (97.9% ±2.9pp) | 4.9 | 8600 | 4.8s | $0.1278 |
| `no-compaction` | 16 | 15/16 (93.8%) | 4.8 | 8508 | 4.8s | $0.0418 |
| `aggressive-compaction` (`context_limit=200`, triggers mid-loop compaction) | 16 | 11/16 (68.8%) | 5.8 | 12361 | 13.6s | $0.0690 |
| `sequential-tools` | 16 | 15/16 (93.8%) | 5.1 | 9473 | 5.9s | $0.0470 |
| `reasoner` (`deepseek-reasoner`) | 16 | 14/16 (87.5%) | 5.5 | 10874 | 6.7s | $0.1134 |

**Focused parallel-tool ablation** (`--filter parallel --variants "baseline:3,sequential-tools:3"`, results in `results/ablation-parallel-deepseek.json`):

| Variant | Runs | Passed | Mean time | Mean tokens |
| --- | --- | --- | --- | --- |
| `baseline` (parallel tool execution) | 3 | 3/3 | **4.29s** | 4557 |
| `sequential-tools` (one tool at a time) | 3 | 3/3 | **7.89s** | 4555 |

What the numbers show:

- **Stability**: baseline repeats scored 16/16, 15/16, 16/16 (1.0 / 0.9375 / 1.0, overall 97.9% ±2.9pp); the only failure (`break-import-cycle#2`) was `stop_reason=max_turns`. Failures in `no-compaction`, `sequential-tools` and `reasoner` were also all `max_turns` — "fixed it but did not stop" remains the dominant failure mode.
- **The mid-loop compaction hook works, and over-aggressive budgets hurt**: `CodingSession` now compacts between tool turns through the kernel `before_turn` hook (anchored usage, from turn 2 on). With a 200-token window it actually triggers: mean tokens +44% (8600→12361), mean time +183% (4.8→13.6s), cost per run +62% ($0.00266→$0.00431), and pass rate drops from 97.9% to 68.8% (five `max_turns` failures). Decision: keep the default threshold and do not use tiny context windows for short tasks. This run also exposed and fixed a real bug in `safe_split_index` (a split could orphan parallel tool results from their tool call and make summary requests fail with HTTP 400), covered by regression tests.
- **Parallel tool calls are now measurable**: on the dedicated task, three independent 1.5s bash calls finish in 4.29s with parallel execution versus 7.89s sequentially (saving ~3.6s ≈ 2×1.5s) at equal tokens/cost/pass rate. Across all 16 tasks the `sequential-tools` pass rate (93.8%) is within repeat noise of baseline (97.9%). Decision: keep parallel scheduling enabled by default.
- **Model choice**: `reasoner` passes 87.5% (two `max_turns`), uses +26% tokens and costs about $0.00709 per run versus $0.00266 for chat (≈**2.7×**) — still not worth making the default on this task set.
- **Reproduce**:
  ```bash
  uv run python scripts/run_ablation.py --variants "baseline:3,no-compaction,aggressive-compaction,sequential-tools,reasoner" --concurrency 4
  uv run python scripts/run_ablation.py --filter parallel --variants "baseline:3,sequential-tools:3" --concurrency 2
  uv run python scripts/run_ablation.py --variants "baseline:3,no-wrap-up" --concurrency 4
  uv run python scripts/run_ablation.py --variants "tight-wrap-up,tight-no-wrap-up" --concurrency 4
  uv run python scripts/run_ablation.py --filter long-session --variants "baseline:5,wide-context:5,no-compaction:3" --concurrency 3
  ```
  Or run the manual `Real-model evals` workflow (`mode=eval|ablation`, requires a `DEEPSEEK_API_KEY` secret, skips with a notice otherwise).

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
