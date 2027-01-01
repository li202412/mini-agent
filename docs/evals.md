# 评测与实测数据

本文件集中记录 mini 项目所有真实模型实测证据：17 任务基线、长会话压缩消融、Anthropic 原生协议对比、最后一轮收尾与并行工具消融、Docker 沙箱真机验证。原始 JSON 均在 [`results/`](results/) 目录；英文版见 [evals.en.md](evals.en.md)。评测方法学（CodingSession 执行、消融变体 × 重复、均值 ± 方差）见 [design.md](design.md)。

## Docker 沙箱验证记录

2026-12-31 在本机 Docker 29.8.0（Linux 引擎）上对真实容器验证。本机直连 Docker Hub 超时，通过镜像源 `docker.m.daocloud.io/library/python:3.12-alpine` 拉取后 `docker tag` 为默认镜像 `python:3.12-alpine`（同一上游镜像，digest `sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc`，`Python 3.12.16`）。

| 验证项 | 实测结果 |
| --- | --- |
| 默认镜像集成测试 | `MINI_TEST_DOCKER=1 uv run pytest -q tests/test_docker_integration.py` → **4 passed in 6.21s** |
| 容器写工作区 | 容器内 `printf data > inside.txt` 成功，宿主机读到 `data` |
| 资源限额 | cgroup v2：`memory.max=536870912`（512m）、`pids.max=256`、`cpu.max=100000 100000`（1 核） |
| 网络隔离 | `/sys/class/net` 仅 `lo`；容器内 `socket.connect(("1.1.1.1", 53))` 抛 `OSError` 被拒 |
| 退出码透传 | `exit 7` → `exit_code=7` |
| 超时 / 取消回收 | `sleep 30` + `timeout=2` 在 2.7s 回收；取消在 2.0s 回收；`docker ps -a` 无 `mini-sandbox-*` 残留 |
| `mini doctor` | `sandbox: ok docker image=python:3.12-alpine` |
| 真实模型 + 默认镜像 | deepseek-chat 3 轮：`write hello.py`（宿主机）→ 容器内 `python hello.py` → 输出 `hello from python sandbox`，TTFT/速度/成本正常显示，无残留容器 |

可复现：

```bash
MINI_TEST_DOCKER=1 uv run pytest -q tests/test_docker_integration.py
# 4 passed in 6.21s（默认 python:3.12-alpine；可用 MINI_TEST_DOCKER_IMAGE 覆盖镜像）
```

注：资源限额、超时/取消与退出码探针另在本地 `mcr.microsoft.com/dotnet/runtime:10.0`（Ubuntu 24.04）上交叉验证过，结果一致。

## 评测

内置 17 个任务（`src/mini_coding/evals/tasks/*.toml`）。10 个核心任务覆盖：修 off-by-one、创建配置文件、跨文件改名、修测试让 `python -m pytest` 通过、跨文件新增函数并使用、grep/glob 搜索并生成报告、修复空输入/零值边界条件、删除未使用函数、按测试新建模块、修复跨包导入。另有 7 个跨文件/行为难题，检查项全部基于行为而非文本匹配：

| 难题任务 | 考察点 | 行为级检查 |
| --- | --- | --- |
| `fix-cache-expiry` | 跨 `cache.py` / `expiry.py` 定位 TTL 边界根因 | `python -m pytest -q` 全绿，且错误比较式不再存在 |
| `add-upper-flag` | 给 argparse CLI 加 `-u / --upper` 且不改默认行为 | 测试套件 + `python -m app hello --upper` 实际输出 `HELLO` |
| `break-import-cycle` | 解除 `models.py` ↔ `serializer.py` 循环导入并保持公有行为 | 测试套件 + `python demo.py` 正常退出 |
| `fix-config-precedence` | 多文件配置优先级 defaults < file_values < env 根因 | pytest + 运行时优先级断言 |
| `fix-retry-boundary` | 1-based `attempt >= max_attempts` 重试边界 | pytest + 运行时断言 |
| `parallel-independent-checks` | 单轮并行发出 3 个各耗时 1.5s 的 bash 调用，再汇总结果 | `result.txt` 内容顺序检查（耗时用于并行/串行消融对比） |
| `long-session-compaction` | 8 个日志文件逐个读取并把匹配 id 写入 `out_N.txt`；任务级 `context_limit=4000` 在默认阈值下触发 mid-loop 压缩 | 逐文件校验 `out_N.txt` 内容（不依赖模型记忆） |

评测集自带质量约束（`tests/test_eval_quality.py`）：每个内置任务在种子工作区上**必须至少失败一个检查项**，避免平凡任务虚高通过率；7 个难题各有一份参考解，用 `FakeProvider` 脚本化跑完 `CodingSession` 完整流程验证可解，全程离线、不花 token；其中并行任务参考解同时断言 3 个 1.5s 调用在 4s 内完成，长会话任务参考解断言 `compactions >= 1`。

```bash
uv run mini eval                                  # rich 表格 + 汇总
uv run mini eval --filter rename                  # 按任务 id 子串过滤
uv run mini eval --json                           # JSON 输出，便于脚本处理
uv run mini eval --tasks ./my-tasks --timeout 120
uv run mini eval --save eval-baseline.json        # 保存本次结果作为基线
uv run mini eval --compare eval-baseline.json     # 与基线对比（表格）
uv run mini eval --json --compare eval-baseline.json  # 对比结果输出 JSON
```

示例输出（示意，非真实运行）：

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

真实模型实测（`deepseek-chat`，2027-01-01，17 个任务，启用最后一轮收尾，基线见 `results/eval-baseline-deepseek-chat.json`）：

| 任务 | 结果 | 轮数 | tokens | 耗时 | 成本 |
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

**17/17 passed**，总计 209672 tokens、94.19s、**$0.0666**（0.10.1 为 236162 tokens、116.12s、$0.0788）。其中 `long-session-compaction` 19 轮、70500 tokens、22.74s、$0.0230（0.10.1 为 18 轮、94556 tokens、35.60s、$0.0340）；其余 16 个任务合计 139172 tokens、71.45s、$0.0436，与 0.10.1 的其余 16 任务（141606 tokens、80.52s、$0.0448）持平略优（运行间波动）。0.10.0 该任务曾出现压缩后 6 轮提前收尾（16/17），修复见 0003 与下节。

### 长会话 mid-loop 压缩专项

`long-session-compaction` 在任务级 `context_limit=4000`、**默认阈值 0.8** 下运行；`baseline` 5 次、`wide-context`（`context_limit=8000`）5 次、`no-compaction` 3 次（`--filter long-session --variants "baseline:5,wide-context:5,no-compaction:3"`，结果见 `results/ablation-long-session-deepseek.json`，规格见 [`0004`](specs/0004-compaction-progress-and-window.md)、[`0003`](specs/0003-preserve-request-across-compaction.md)、[`0002`](specs/0002-long-session-mid-loop-compaction.md)）：

| 变体 | 通过 | 平均轮数 | 平均压缩次数 | 平均 tokens | 平均耗时 | 每 run 成本 |
| --- | --- | --- | --- | --- | --- | --- |
| `baseline`（4k 窗口，5 次） | **5/5** | 19.6 | **8.0** | **73445** | 23.8s | **$0.0240** |
| `wide-context`（8k 窗口，5 次） | **5/5** | 18.6 | **3.2** | **103951** | 15.6s | **$0.0303** |
| `no-compaction`（关闭压缩，3 次） | 3/3 | 19.0 | 0.0 | **161262** | 12.6s | **$0.0447** |

- **0.10.1 的 16.2 次压缩/run 多数在空转**：诊断显示一次 19 次压缩里 16 次 `removed=1` —— 待压缩前缀只剩上一条摘要消息，`safe_split_index` 为保住最近工具交换把切分点留在摘要后，结果每轮都在重写摘要，tokens 出现 `1774→1793` 不降反增，摘要从 571 膨胀到 744 tokens，却继续触发压缩；另有切分只回收约 40 tokens 的小交换却付出一次完整摘要请求。
- **三项改动**（详见 spec 0004）：① `plan_compaction` 要求前缀含真实内容且可回收 token ≥ `max(1, keep_tokens // 8)`，否则把切分点右移到下一个安全工具交换边界、把更多真实交换折进摘要，找不到边界就返回 `None`（不做无进展压缩）；② `render_transcript` 把上一版摘要渲染成 `## Previous summary`（不重复 pinned request 与继续指令），摘要提示要求合并上一版摘要、精简到 200 词内并丢弃过期细节；③ `CodingSession._can_compact()` 在首轮、mid-loop 与溢出恢复前统一判断，跳过时不再发孤立的 `CompactionStarted` / 摘要请求。
- **收益与代价（如实记录）**：4k baseline 5/5，压缩 8.0 次/run（−51%），tokens 73445（对比 0.10.1 −26%；对比关闭压缩 −55%），每 run $0.0240（对比关闭压缩 −46%），耗时 23.8s（仍为关闭压缩的 1.9×，每次摘要仍是独立 LLM 请求）。8k `wide-context` 5/5，3.2 次压缩/run，tokens 103951（对比关闭压缩 −36%），$0.0303/run（−32%），耗时 15.6s（仅 1.23×）：窗口接近真实比例时重新拿回成本/时间优势；4k 更省 token/成本但延迟更高，8k 更快但保留更多原文。
- **仍已知的限制**：摘要输出实测仍约 420–700 tokens（200 词目标未严格达成）；4k 小窗口下压缩仍较频繁。0.10.0/0.10.1 的旧长会话数字已被本次结果取代。

### Anthropic 原生协议对比实测（0.12.0）

同一个 `deepseek-chat` 分别走 OpenAI 协议与 Anthropic Messages 协议跑同一套 17 任务（Anthropic 协议运行：`mini eval --provider anthropic --base-url https://api.deepseek.com/anthropic --model deepseek-chat --timeout 180 --save results/eval-anthropic-deepseek-chat.json`，规格见 [`0005`](specs/0005-anthropic-provider.md)）：

| 协议 | 通过 | 总 tokens（输入 / 输出） | 总耗时 | 总成本（参考价） | long-session 轮数 / 压缩 |
| --- | --- | --- | --- | --- | --- |
| OpenAI Chat Completions（`https://api.deepseek.com/v1`） | 17/17 | 209,672（197,680 / 11,992） | 94.19s | $0.0666 | 19 轮 / 8 次 |
| Anthropic Messages（`https://api.deepseek.com/anthropic`） | **17/17** | 228,125（213,987 / 14,138，+8.8%） | 101.89s（+8.2%） | $0.0733 | 24 轮 / 12 次 |

- **结论**：同一模型在原生 Anthropic Messages 协议下 17/17 全过（含 mid-loop 压缩与并行工具任务）；总 tokens / 耗时差异约 +8%，但各任务波动方向不一（如 `fix-cache-expiry` 反而从 18.2k 降到 13.1k），属单次运行模型行为差异，不足以据此判定协议优劣（要下强结论需多次重复消融）。
- **验证边界**：本机未配置官方 `ANTHROPIC_API_KEY`，未打官方 `api.anthropic.com`；离线用 `httpx.MockTransport` 钉住官方 Claude 事件格式（thinking/signature/input_json_delta/stop_reason/usage），真机通过 DeepSeek 的 Anthropic 兼容端点验证协议端到端行为，另有子进程 E2E 测试验证 CLI 工具循环。
- **协议实现细节**：`tool_use` / `tool_result` 块映射、相邻同 role 合并保证严格交替、`partial_json` 累积到块结束、`max_tokens` 映射为 `length` 触发终端截断告警、`529` overloaded 可重试、`prompt is too long` 归类 `context_overflow` 接入强制压缩重试；`cache_key` 对 Anthropic 忽略（无 `prompt_cache_key` 字段）。

### 消融与稳定性实测

**最后一轮收尾专项（当前默认开启）**：先看普通 16 任务，再看 3 轮预算压力。结果见 `results/ablation-wrap-up-deepseek.json` 与 `results/ablation-wrapup-stress-deepseek.json`，规格见 [`specs/0001-final-turn-wrap-up.md`](specs/0001-final-turn-wrap-up.md)。

| 场景 | 变体 | 通过 | 轮数均值 | tokens 均值 | 耗时均值 | 总成本 |
| --- | --- | --- | --- | --- | --- | --- |
| 正常预算 | `baseline`（收尾开启，3 次重复） | 48/48（100% ±0.0pp） | 4.9 | 8915 | 5.1s | $0.1337 |
| 正常预算 | `no-wrap-up`（收尾关闭） | 16/16（100%） | 4.9 | 8747 | 5.0s | $0.0436 |
| 预算压力 `max_turns=3` | `tight-wrap-up`（收尾开启） | **6/16（37.5%）** | 2.9 | 3570 | 2.3s | $0.0189 |
| 预算压力 `max_turns=3` | `tight-no-wrap-up`（收尾关闭） | **4/16（25.0%）** | 2.9 | 4436 | 2.4s | $0.0222 |

- **正常预算**：两种变体都 100%，本轮没有任务耗尽轮数，因此测不出差异、也没有引入回退（tokens +2% 属噪声）。
- **预算紧张时收益明确**：3 轮上限下，收尾开启 6/16 vs 关闭 4/16（+12.5pp），收尾开启的失败里已无 `stop_reason=max_turns`（全部变成「检查未通过」），关闭时 8 个失败全是 `max_turns`；同时 tokens −19.5%、成本 −15%，因为最后一轮不再发起无用的工具调用。
- **结论**：收尾机制只在预算真正触底时生效，保持默认开启；它把「改对了但收不了尾」变成「正常总结并结束」，对正常长预算无副作用。

**0.9.0 基线消融（启用收尾之前，16 任务 × 5 变体，`--concurrency 4`；结果见 `results/ablation-deepseek-chat.json`）**：

| 变体 | 运行数 | 通过 | 轮数均值 | tokens 均值 | 耗时均值 | 总成本 |
| --- | --- | --- | --- | --- | --- | --- |
| `baseline`（3 次重复） | 48 | 47/48（97.9% ±2.9pp） | 4.9 | 8600 | 4.8s | $0.1278 |
| `no-compaction` | 16 | 15/16（93.8%） | 4.8 | 8508 | 4.8s | $0.0418 |
| `aggressive-compaction`（`context_limit=200`，触发 mid-loop 压缩） | 16 | 11/16（68.8%） | 5.8 | 12361 | 13.6s | $0.0690 |
| `sequential-tools` | 16 | 15/16（93.8%） | 5.1 | 9473 | 5.9s | $0.0470 |
| `reasoner`（`deepseek-reasoner`） | 16 | 14/16（87.5%） | 5.5 | 10874 | 6.7s | $0.1134 |

**并行工具调用专项消融**（`--filter parallel --variants "baseline:3,sequential-tools:3"`，结果见 `results/ablation-parallel-deepseek.json`）：

| 变体 | 运行数 | 通过 | 平均耗时 | 平均 tokens |
| --- | --- | --- | --- | --- |
| `baseline`（并行执行工具） | 3 | 3/3 | **4.29s** | 4557 |
| `sequential-tools`（串行执行工具） | 3 | 3/3 | **7.89s** | 4555 |

能得出的结论：

- **稳定性**：baseline 三次重复分别为 16/16、15/16、16/16（1.0 / 0.9375 / 1.0，总体 97.9% ±2.9pp）；唯一失败 `break-import-cycle#2` 为 `stop_reason=max_turns`。`no-compaction`、`sequential-tools`、`reasoner` 的失败也全部是 `max_turns`——当前任务集的主要失败模式仍是「收不了尾」。
- **mid-loop 压缩钩子有效，但过激会伤效果**：`CodingSession` 新增内核 `before_turn` 钩子，在第 2 轮起每次请求前按锚定 usage 检查并压缩。`aggressive-compaction`（200 tokens 窗口）实测触发：tokens 均值 +44%（8600→12361）、耗时 +183%（4.8→13.6s）、单次成本 +62%（$0.00266→$0.00431）、通过率从 97.9% 掉到 68.8%（5 个失败全部 `max_turns`）→ 结论：默认阈值保持不变，不要为小任务设置过小上下文窗口。该轮还暴露并修复了 `safe_split_index` 的真实 bug（切分可能把并行工具结果和对应 tool_call 拆开，导致摘要请求 400），已补回归测试。
- **并行工具调用现在可测**：专项任务里 3 个各 sleep 1.5s 的独立 bash 调用，并行 4.29s vs 串行 7.89s（省下约 3.6s ≈ 2×1.5s），tokens/成本/通过率一致；16 任务全量里 `sequential-tools` 与 baseline 的通过率差异（93.8% vs 97.9%）落在重复噪声内。结论：并行调度在能产生并行工具调用时收益明确，应保持默认开启。
- **模型选择**：`reasoner` 通过率 87.5%（2 个 `max_turns`），tokens +26%，单次成本约 $0.00709 vs chat $0.00266（≈**2.7×**）→ 在当前任务集上仍不值得作为默认模型。
- **复现**：
  ```bash
  uv run python scripts/run_ablation.py --variants "baseline:3,no-compaction,aggressive-compaction,sequential-tools,reasoner" --concurrency 4
  uv run python scripts/run_ablation.py --filter parallel --variants "baseline:3,sequential-tools:3" --concurrency 2
  uv run python scripts/run_ablation.py --variants "baseline:3,no-wrap-up" --concurrency 4
  uv run python scripts/run_ablation.py --variants "tight-wrap-up,tight-no-wrap-up" --concurrency 4
  uv run python scripts/run_ablation.py --filter long-session --variants "baseline:5,wide-context:5,no-compaction:3" --concurrency 3
  ```
  也可在 Actions 手动触发 `Real-model evals` workflow（`mode=eval|ablation`，需 `DEEPSEEK_API_KEY` secret，缺失时自动跳过）。

任务文件格式：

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

- 检查类型：`file_exists`、`file_contains`、`file_not_contains`、`command_succeeds`（`python ...` 自动替换为当前解释器）
- 每个任务在独立临时工作区运行，统计 `turns`、`usage`、`duration_seconds`、`stop_reason`、失败检查详情
- `--save` 写入与 `--json` 相同结构的结果数组；`--compare` 按任务输出 `improved / regressed / same / new / missing`
- 退出码：全部通过 0，有失败 1，加载/配置错误或基线读取失败 2
