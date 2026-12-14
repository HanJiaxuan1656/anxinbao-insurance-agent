# 评测记录

本目录保留条款检索和多轮对话的题库、原始记录与报告。2026-12-14 更新多轮评测规则，并用三次历史采集复核结果。

## 文件清单

| 文件 | 评测对象 | 核心指标与结论 |
| --- | --- | --- |
| [`rag-30-4modes-report.md`](rag-30-4modes-report.md) | 30 题条款检索（`dense` / `bm25` / `hybrid` / `hybrid_rerank`） | `hybrid_rerank` 在 30 题上达到 `hit_rate@1 = 1.0`、`mrr@1 = 1.0`，`p50 / p95` 延迟 `493.71 / 882.74 ms`。 |
| [`rag-review-30-decisions.md`](rag-review-30-decisions.md) | 30 题证据复核记录 | 10 份原 PDF 的 SHA-256、页码与原文定位机检通过，AI 辅助语义复核 30/30 `approved`（非人工金标准）。 |
| [`rag-reviewed-30.jsonl`](rag-reviewed-30.jsonl) | 30 题 RAG 评测基准集 | 含题目、产品 ID、条款文件名、PDF SHA-256 与标准证据页码。 |
| [`agent-workflows-regression-report.md`](agent-workflows-regression-report.md) | Agent 工作流确定性离线回归 | 覆盖推荐/确认/转人工/理赔/审核/鉴权 7 类核心场景（319 项后端离线回归，含 47 项评测脚本测试，内存替身隔离外部依赖）。 |
| [`e2e-multiturn-30.jsonl`](e2e-multiturn-30.jsonl) | 30 轮分组多轮端到端回答评测基准集 | 按 `session_group` 编成 20 个会话组，同组共享 `thread_id`；判据为 `expect.expected_behavior`。 |
| [`e2e-multiturn-report.md`](e2e-multiturn-report.md) | 多轮对话复核报告 | 最近一次归档中 29/30 轮通过复核，12/12 道条款题的引用可定位，3/3 轮合理追问。三类业务中仅保存方案测到办理回执。 |
| [`results/`](results/) | 逐题/逐轮原始记录与运行元数据 | 2026-12-02 归档 RAG 运行（120 条记录 + `report.json` + `run.json`）、2026-12-12 当前配置 RAG 重跑，以及 2026-12-12 三次分组多轮端到端采集（各 30 基准轮 + 2 确认轮，工具前后与提示词边界对照）；指标分别由 `scripts/eval_rag.py` 与 `scripts/eval_e2e.py` 重算生成。 |

## 复现方式

评测脚本位于 [`agentService/scripts/eval_rag.py`](../../agentService/scripts/eval_rag.py)，离线重算与在线重跑共用同一套指标函数（NFKC + 空白归一化包含匹配、Hit@k / evidence_recall@k / MRR@k、p50 / p95 线性插值）。

```bash
cd agentService

# 离线：从归档逐题记录重算指标并与归档 report.json 逐项比对，无需 API Key / Milvus / PostgreSQL
python scripts/eval_rag.py --offline

# 在线：在当前知识库上重跑四模式，需要 DASHSCOPE_API_KEY、Milvus 与 PostgreSQL
python scripts/eval_rag.py --live
python scripts/eval_rag.py --live --limit 1   # 接口 smoke 验证
```

`--offline` 会输出与归档报告的最大绝对误差（当前归档比对结果为 `0.000e+00`，0 项差异），并把重建报告写入 `results/<归档目录>/report.md`；加 `--write-report` 才覆盖本目录的 `rag-30-4modes-report.md`。`--live` 的结果按时间戳与 git 短 hash 落在 `results/` 下，包含 `records.jsonl` / `report.json` / `run.json` / `report.md`。

## 分组多轮端到端回答评测

### 三次归档的复核结果

下表使用同一套 v4 评分规则对 2026-12-12 的历史记录离线重算。三次采集的模型均记为 `deepseek-v4.1-flash`，每次包含 20 组会话、30 个基准轮和 2 个自动确认轮。原记录、AI 辅助标注、旧版报告和运行笔记保留在各自目录中。

| 采集时间与原始记录 | 原标注正确 | 复核后正确 | 阶段达标 | 有效引用 | 整轮 P50 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [19:04:36](results/e2e-multiturn-20261212-190436-ea22b90/) | 26/30 | 26/30 | 27/30 | 9/12 | 8.83 秒 |
| [19:43:06](results/e2e-multiturn-20261212-194306-ea22b90/) | 29/30 | 29/30 | 30/30 | 12/12 | 11.54 秒 |
| [20:05:21](results/e2e-multiturn-20261212-200521-ea22b90/) | 30/30 | 29/30 | 29/30 | 12/12 | 10.98 秒 |

第一次采集的 `mt-001`、`mt-007`、`mt-009` 没有有效角标。第三次的 `mt-016` 请用户在方案卡片中“确认投保”，同轮卡片只要求确认保存，紧接着的回执也只说明保存成功。可查[原始对话](results/e2e-multiturn-20261212-200521-ea22b90/records.jsonl#L25)与[原标注](results/e2e-multiturn-20261212-200521-ea22b90/annotations.jsonl#L24)。三次运行的 Git 简写相同，缺少采集时的工作区指纹，无法单独归因于某项改动。

### 如何复现

在 `agentService` 目录运行[评测脚本](../../agentService/scripts/eval_e2e.py)。以下命令均可离线执行。

```bash
python scripts/eval_e2e.py --self-check
python scripts/eval_e2e.py --score --run e2e-multiturn-20261212-190436-ea22b90
python scripts/eval_e2e.py --score --run e2e-multiturn-20261212-194306-ea22b90
python scripts/eval_e2e.py --score --run e2e-multiturn-20261212-200521-ea22b90 --write-report
python -B -m unittest discover -s tests -p test_eval_e2e.py
```

`--score` 默认选择最近一次有记录的运行。旧版归档的复核结果写入仓库根目录的 `output/evaluation/<运行名>/report.json` 和 `report.md`，保留当时的报告。v2 采集的报告写在各自的运行目录中。`--write-report` 另行更新本目录的[汇总报告](e2e-multiturn-report.md)。

### v4 评分口径

- **回答正确率与阶段达标率**分别来自 `answer_correct` 和 `task_success` 标注。只统计实际采集、存在对应标注的基准轮。`annotated_answer_accuracy` 和 `annotated_task_success_rate` 保留原分数。请求错误、缺少必需引用、确认阶段错误或动作文案冲突会使对应轮次无法通过复核。`issues` 给出题号和原因。无标注时主观分数为空。
- **有效引用覆盖率**统计 `citation_required=true` 的轮次。正文须包含 `[ref-001]` 形式的角标。每个编号都须对应本轮唯一、非空的条款内容，并与题目指定的 `product_id`、`clause_name` 一致。引用蕴含支持率还要求已有语义标注为 `supported`，缺少语义标注或 `n/a` 的轮次不进入该项分母。
- **追问和出卡**按题目输入区分。保留全部 4 轮的 `expect.interrupt_type`，历史匹配率仍为 1/4。`mt-026`、`mt-028`、`mt-029` 增加 `interrupt_policy=clarify`，表示缺少出险说明或联系方式。它们按追问阶段标注和有无提前出卡计分。只有 `mt-014` 要求当轮给出可确认的方案草稿。未要求但实际出现的卡片单列在 `extra_interrupt_ids` 中。
- **确认回执**以实际触发确认的基准轮为分母，检查紧随其后的同会话决策是否返回对应业务的成功文案和编号。历史确认轮误用了下一题编号，按相邻顺序和会话匹配。新记录还须核对 `parent_id`、`draft_id`。出错、缺失、再次中断或编号不符均不算成功。决策轮不进入回答评分或整轮耗时。
- **办理测试覆盖率**按会话组和业务类型合并。涉及方案、理赔、工单三类目标，只有方案要求办理，覆盖 1/3。**办理完成率**仅统计要求办理的流程，有对应回执才算完成，本次为 1/1。接口回执无法证明数据库状态、实际承保或资金到账。
- **可复现性**从 v2 起保存题库快照、选中题号、Git 提交与源码变更状态、源码和显式模型配置的 SHA-256。评分优先使用运行目录的快照，指纹不符会停止。旧归档按题号、问题、会话组、轮次和类别核对。运行信息仅反映采集端可见的文件与配置，无法证明远程服务使用了相同版本。

新采集会消耗模型额度并在演示账号下创建业务数据。确认逻辑、归档内容及运行条件见[脚本说明](../../agentService/scripts/README.md#分组多轮端到端回答评测)。

## 已知评测边界

- RAG 评测衡量的是给定 `product_id` 下的父块证据命中与延迟，**不直接等价于端到端回答准确率或引用语义蕴含**。
- 端到端评测中的 12 道条款题全部与检索题库重合，只涉及 4 款产品。标注由 AI 辅助完成，业务动作检查只能识别部分中文措辞。理赔与工单仅覆盖信息追问，仍需补充独立样本与完整办理用例。
- **两次运行配置不同，指标不可直接对比**：2026-12-02 归档运行使用 `ollama` / `qwen3-embedding8:latest`（4096 维）与 collection `insurance_qwen3_embedding_v1`；2026-12-12 重跑使用当前生产的 DashScope `qwen3.7-text-embedding-flash` 与 collection `insurance_collection`。归档运行中 `dense` hit@1 仅 `0.4667`、需重排才达 `1.0`；当前配置下 `dense` 已达 `0.9667`、`hybrid` 无需重排即 `1.0`，语义重排只增加延迟。这说明「是否需要重排」取决于 embedding 质量，不能把归档报告的相对优劣外推到当前配置。
