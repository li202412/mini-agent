# 0006 — SWE-bench Verified 子集真实评测（替换"自建任务"作为主证据）

## 背景与目标

仓库当前的评测主证据是 17 个自建短任务（3–8 轮），`long-session-compaction` 也是合成任务。
它们能自证机制（压缩/收尾/并行），但不能证明「在真实代码库里修 bug」的能力。
本规格把主证据升级为 **SWE-bench Verified 的固定子集**：真实 GitHub issue + 官方测试判定。

数据集：`princeton-nlp/SWE-bench_Verified`（500 题，MIT 许可），字段
`instance_id / repo / base_commit / problem_statement / test_patch / patch（金标准，不喂给模型）/ FAIL_TO_PASS / PASS_TO_PASS / version / difficulty`。

## 设计

1. **数据接入（`mini_coding/evals/swebench/dataset.py`）**
   - `SweInstance` 只带模型需要/判题需要的字段（不含金标准 `patch` 与 `hints_text`）；
   - `load_swe_instances(path)` 读 JSONL：字段校验、行号报错、重复 instance_id 报错；
     `FAIL_TO_PASS`/`PASS_TO_PASS` 接受 JSON 字符串（数据集原样）或列表两种形态；
   - `select_instances(instances, count, seed)` 固定随机种子的确定性抽样（按 instance_id 排序后抽样）；
   - `scripts/build_swe_subset.py` 用 `uv run --with pyarrow` 从 parquet 生成子集 JSONL
     （运行时零新增依赖，仓库不引入 pyarrow）。
2. **编排（`runner.py`，离线可测）**
   - `InstanceExecutor` 协议：`prepare / run_agent / run_tests / cleanup`；
     `run_agent` 返回 `AgentOutcome(patch, turns, tokens, cost_usd, error, timed_out)`；
     `run_tests` 返回 `TestReport(fail_to_pass_results, pass_to_pass_results)`；
   - `run_swe_instance`：prepare → run_agent → 提取 patch → run_tests（执行器负责先应用
     test_patch）→ cleanup（finally）；resolved = FAIL_TO_PASS 全过 **且** PASS_TO_PASS 全保；
   - 失败归因：`resolved / no_patch / agent_error / timeout / fail_to_pass_failed /
     pass_to_pass_failed / fail_and_pass_failed`；
   - `run_swe_instances` 并发执行（信号量）+ `SweSummary`（resolved 数/率、归因分布、
     平均轮数/tokens/成本）+ JSON 序列化。
3. **执行（PR B，`docker_executor.py`）**
   - 官方镜像 `swebench/sweb.eval.x86_64.<instance_id>`：容器内 `pip install` minicoding wheel，
     以 `/testbed` 为工作区运行真实 CLI（`--yolo`，API 走宿主网络），agent 结束后
     `git diff` 提取 patch，应用 test_patch 后运行官方测试命令并按测试 id 解析日志；
   - 离线单测用假 docker 后端驱动同一协议。
4. **真实规模（PR C/D）**
   - 先 5 题 sympy 冒烟，再扩到 12–15 题（磁盘 95G 约束内，按实际镜像体积定）；
   - 报告含 resolved%、单题 tokens/成本/轮数、失败归因分布，README 主证据随之替换。

## 公平性边界（如实记录）

- 模型只见 `problem_statement`，不见金标准 `patch` / `hints_text` / `test_patch`；
- 子集选择固定随机种子并在报告中写明选择规则；不为结果调选题目；
- SWE-bench 是 pass/fail 判定，与自建任务的检查互不影响；两者并存，自建任务保留为
  机制级回归（压缩/收尾/并行）。

## 验收结果

（实现后填写）
