# 评测记录

本目录保留条款检索和多轮对话的题库、原始记录与报告。除 30 轮主基准外，[`results/e2e-multiturn-20261214-150518-pooled/`](results/e2e-multiturn-20261214-150518-pooled/) 归档了 **84 组、150 基准轮**的修复前隔离扩展评测。

## 文件清单

| 文件 | 评测对象 | 核心指标与结论 |
| --- | --- | --- |
| [`rag-30-4modes-report.md`](rag-30-4modes-report.md) | 30 题条款检索（`dense` / `bm25` / `hybrid` / `hybrid_rerank`） | `hybrid_rerank` 在 30 题上达到 `hit_rate@1 = 1.0`、`mrr@1 = 1.0`，`p50 / p95` 延迟 `493.71 / 882.74 ms`。 |
| [`rag-review-30-decisions.md`](rag-review-30-decisions.md) | 30 题证据复核记录 | 10 份原 PDF 的 SHA-256、页码与原文定位机检通过，AI 辅助语义复核 30/30 `approved`（非人工金标准）。 |
| [`rag-reviewed-30.jsonl`](rag-reviewed-30.jsonl) | 30 题 RAG 评测基准集 | 含题目、产品 ID、条款文件名、PDF SHA-256 与标准证据页码。 |
| [`agent-workflows-regression-report.md`](agent-workflows-regression-report.md) | Agent 工作流确定性离线回归 | 覆盖推荐/确认/转人工/理赔/审核/鉴权 7 类核心场景（340 项后端离线回归，含 47 项评测脚本测试，内存替身隔离外部依赖）。 |
| [`e2e-multiturn-30.jsonl`](e2e-multiturn-30.jsonl) | 30 轮分组多轮端到端回答评测基准集 | 按 `session_group` 编成 20 个会话组，同组共享 `thread_id`；判据为 `expect.expected_behavior`。 |
| [`e2e-multiturn-report.md`](e2e-multiturn-report.md) | 多轮对话复核报告 | 最近一次 30 轮归档中 29/30 轮通过复核，12/12 道条款题的引用可定位，3/3 轮合理追问。三类业务中仅保存方案测到办理回执。 |
| [`engineering-regression.jsonl`](engineering-regression.jsonl) | 6 题独立工程回归集 | 覆盖单产品、多产品对比、无答案拒答、`claim_confirm` 与 `handoff_confirm` 完整办理回执。 |
| [`results/`](results/) | 逐题/逐轮原始记录与运行元数据 | 2026-12-02 归档 RAG 运行、2026-12-12 / [`2026-12-14`](results/20261214-145559-live-4f6356d/report.md) 当前配置 RAG 重跑、2026-12-12 三次 30 轮采集，以及 [`e2e-multiturn-20261214-150518-pooled`](results/e2e-multiturn-20261214-150518-pooled/report.md)（84 组 150 基准轮修复前基线）；指标分别由 `scripts/eval_rag.py` 与 `scripts/eval_e2e.py` 重算生成。 |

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

### 扩展隔离评测基线（84 组 / 150 基准轮，修复前）

[`results/e2e-multiturn-20261214-150518-pooled/report.md`](results/e2e-multiturn-20261214-150518-pooled/report.md) 汇总了 8 批隔离库采集（含 4 个自动确认轮，数据库观察记录见同目录 `observations.json`）：

- **事实与引用**：基准事实覆盖率 **`0.9880（164/166）`**、逐题全覆盖 **`0.9789（93/95）`**、有效引用覆盖率 **`0.9712（101/104）`**、跨产品对比 **`9/9（1.0000）`**。
- **业务回执**：必须出卡匹配率 `4/5`、办理完成率 `4/5`、办理测试覆盖率 `5/9`（`ext-claim`、`ext-ticket`、`ext-plan`、`ext-keep-only` 均拿到成功回执）。
- **整轮延迟**：P50 / P95 / 最大值分别为 `10758.36 / 18036.50 / 24808.71 ms`（`clause_qa` P50 `11753.14 ms`，`cross_product_compare` P50 `16644.81 ms`）。
- **暴露的主要问题**：`mt-014/015/017`（漏卡/额外卡及把保存方案误述为投保）、`ext-094`（缺 `ref-002` 原文）、`ext-097/098`（未购产品问赔付进 `claim` 查不到条款）、`ext-103`（信息不足提前出卡）。当前归档无人工主观标注（`0/150`）。

### 2026-12-23 P0/P1 修复复测、重排开关对照与延迟拆解

> 本节为本地实测产出（目录位于被 `.gitignore` 忽略的 `output/evaluation/`，未入库），可用下方命令复现。

1. **隔离边界集修复对比（`ext-limits-28` / `ext-limits-32`，4 轮）**
   - 补齐 `claim_agent` 的 `resolve_product_by_name`、微调 `intent_router` 规则、修复 `eval_isolated.py`（补建 `agent_audit_logs`、修正 `claims.requested_amount`）并签发全量 48 款产品 `rag_ingestion_manifest` 后：
   - 对比旧本地记录 `isolated-20261214-173700-793022` → 新实测 `isolated-20261223-125103-325643`：事实覆盖 `0/7 → 7/7`、有效引用 `0/4 → 4/4`、请求错误 `2 → 0`、整轮 P50 `22.93s → 9.54s`（其中 LLM `8514.98ms` / 工具 `954.22ms` / 平均 `4.0` 次 LLM / P50 输入 `15304.5` tokens）；同源 Judge 打标 `4/4` 正确、`4/4` 阶段达标、`4/4` 引用蕴含支持。
2. **30 题在线 RAG 四模式复跑（`output/evaluation/rag/20261223-125641-live-59f8d36`）**
   - `dense` `0.9667`（P50 `666.37ms` / P95 `1216.24ms`）、`bm25` `0.8667`（P50 `67.07ms` / P95 `106.97ms`）、`hybrid` **`1.0000`**（P50 **`697.09ms`** / P95 **`1076.43ms`**）、`hybrid_rerank` **`1.0000`**（P50 `1118.16ms` / P95 `1612.46ms`）。与 [`2026-12-14`](results/20261214-145559-live-4f6356d/report.md) 归档结论一致：当前 embedding 下远程重排增加 **+421ms P50 / +536ms P95** 延迟，无召回增益。
3. **端到端回归集 `RAG_ENABLE_RERANK` 对照（`ext-eng-1~6`，6 轮 + 2 确认轮）**
   - `true`（`isolated-20261223-125811-679247`）与 `false`（Milvus 内置 RRF，`isolated-20261223-125921-050358`）均达成 `8/8` 事实覆盖、`3/3` 有效引用、`2/2` 办理回执（`claim_confirm` + `handoff_confirm`）。
   - 关闭重排后，`query_product_clause` 平均耗时 **`1728.87 → 1090.33 ms`（-36.9%）**，工具总耗时 P50 **`1242.56 → 662.11 ms`（-46.7%）**；但整轮 P50 仅 **`10002.35 → 9806.15 ms`**（LLM 总耗时 P50 `8707.69` vs `8658.99 ms`，**约占 88%**），说明下一步延迟优化应优先压减串行 LLM 调用跳数与输入 tokens。
   - `false` 组经 Judge 打标：`6/6` 正确、`6/6` 阶段达标、`3/3` 引用蕴含支持。
4. **LLM-as-a-Judge 检出验证（`pooled` 8 轮压力样本）**
   - 在 `mt-014/015/017` 与 `ext-001/094/097/098/103` 上实测 [`eval_judge.py`](../../agentService/scripts/eval_judge.py)：精准检出 `mt-017` 业务边界违规（`policy_boundary_ok=false`）、`ext-094` 缺原文（`citation_entailment=unsupported`，规则复核同步将其从原标注正确率 `2/8` 否决至 `1/8`）及 `ext-103` 提前出卡，业务边界合规率 `7/8`。

### 如何复现

在 `agentService` 目录运行[评测脚本](../../agentService/scripts/eval_e2e.py)与[隔离评测脚本](../../agentService/scripts/eval_isolated.py)：

```bash
# 离线自检与重算
python scripts/eval_e2e.py --self-check
python scripts/eval_e2e.py --score --run e2e-multiturn-20261212-190436-ea22b90
python scripts/eval_e2e.py --score --run e2e-multiturn-20261212-194306-ea22b90
python scripts/eval_e2e.py --score --run e2e-multiturn-20261212-200521-ea22b90 --write-report
python scripts/eval_isolated.py --regression
python -B -m unittest discover -s tests -p test_eval_e2e.py

# 在线隔离复测（需本机 PG、Milvus 与 DASHSCOPE_API_KEY，会产生少量额度消耗）
python scripts/eval_isolated.py --live --groups ext-limits-28 ext-limits-32
RAG_ENABLE_RERANK=false python scripts/eval_isolated.py --live --regression

# 离线 LLM-as-a-Judge 打标与指定标注文件重算（支持 --limit / --compare-annotations）
python scripts/eval_e2e.py --judge --run <运行目录名> --case-ids <可选题号列表>
python scripts/eval_e2e.py --score --run <运行目录名> --annotations <annotations.judge.jsonl>
```

`--score` 默认选择最近一次有记录的运行。旧版归档的复核结果写入仓库根目录的 `output/evaluation/<运行名>/report.json` 和 `report.md`，保留当时的报告。v2 采集的报告写在各自的运行目录中。`--write-report` 另行更新本目录的[汇总报告](e2e-multiturn-report.md)。

### 条款短链路对照

[条款回归集](clause-regression.jsonl)共 10 个会话、12 轮，独立于原有 6 题工程集。8 个首轮问题覆盖缴费年限、等待期、保障金额、保险期间、免赔额和犹豫期。另有 2 轮上下文追问，以及 2 个只有部分依据的问题：指定医院是否能直接结算、某药是否在清单内。后两题要求引用已知规则并承认无法确认具体名单，不能只凭出现角标就判对。

在 `agentService` 下运行，以下命令不调用远程模型：

```powershell
python -B scripts/eval_isolated.py --clause-regression
python -B -m unittest tests.test_clause_fast_path tests.test_evidence tests.test_claim_flow
```

[对照测试](../../agentService/tests/test_clause_fast_path.py)读取部署目录中的产品名称，固定条款返回值和模型输出，在同一顾问子图分别开关短链路。8 个标准首轮问题中，普通路径按脚本依次选择名称工具、选择条款工具、生成答案（3 次顾问模型调用），短链路由程序调用相同工具、模型生成答案（1 次）。两边都保留相同引用。父图意图识别不在这个计数中。这里验证的是调用次数和引用持久化，不是线上时延、Token 降幅或回答正确率。

需要实测时，在配置好独立测试库、Milvus 和模型的环境里运行以下对照。**两次都会调用外部服务，消耗模型额度。** 固定模型、知识库版本和重排配置，分别检查 `output/evaluation/isolated-*/` 下 `run.json` 的 `rag_clause_fast_path` 与 `records.jsonl` 的逐轮数据。按同一题号比较 `llm_calls`、`input_tokens`、`first_text_ms` 和 `latency_ms`，将 8 个首轮问题与 4 个对照轮分开，人工核对回答与引用。不要用小样本单次耗时当作稳定收益。

```powershell
$original = $env:RAG_CLAUSE_FAST_PATH
try {
    foreach ($enabled in 'false', 'true') {
        $env:RAG_CLAUSE_FAST_PATH = $enabled
        python -B scripts/eval_isolated.py --clause-regression --live
        if ($LASTEXITCODE -ne 0) { throw '隔离评测未完成' }
    }
} finally { $env:RAG_CLAUSE_FAST_PATH = $original }
```

### v5 评分口径

- **医疗金额与引用一致率**是 v5 新增的局部检查。只统计要求引用、角标有效且能解析出明确医疗金额的轮次。按后置角标组匹配一般医疗、重疾医疗和免赔额，统一元与万元。例：把一般医疗 300 万元和重疾医疗 600 万元对调，旧的数字覆盖仍是 2/2，但该项不通过，并否决相应的复核正确、阶段达标和引用支持。没有可解析声明时不计分。规则无法穷举中文表达，也不判断否定、适用条件或同一角标组内多产品的归属。线上和评分共用规则，不是独立语义裁判。此处以上的历史归档保留原评分版本。

- **回答正确率与阶段达标率**分别来自 `answer_correct` 和 `task_success` 标注。只统计实际采集、存在对应标注的基准轮。`annotated_answer_accuracy` 和 `annotated_task_success_rate` 保留原分数。请求错误、缺少必需引用、确认阶段错误或动作文案冲突会使对应轮次无法通过复核。`issues` 给出题号和原因。无标注时主观分数为空。
- **有效引用覆盖率**统计 `citation_required=true` 的轮次。正文须包含 `[ref-001]` 形式的角标。每个编号都须对应本轮唯一、非空的条款内容，并与题目指定的 `product_id`、`clause_name` 一致。引用蕴含支持率还要求已有语义标注为 `supported`，缺少语义标注或 `n/a` 的轮次不进入该项分母。
- **追问和出卡**按题目输入区分。保留全部 4 轮的 `expect.interrupt_type`，历史匹配率仍为 1/4。`mt-026`、`mt-028`、`mt-029` 增加 `interrupt_policy=clarify`，表示缺少出险说明或联系方式。它们按追问阶段标注和有无提前出卡计分。只有 `mt-014` 要求当轮给出可确认的方案草稿。未要求但实际出现的卡片单列在 `extra_interrupt_ids` 中。
- **确认回执**以实际触发确认的基准轮为分母，检查紧随其后的同会话决策是否返回对应业务的成功文案和编号。历史确认轮误用了下一题编号，按相邻顺序和会话匹配。新记录还须核对 `parent_id`、`draft_id`。出错、缺失、再次中断或编号不符均不算成功。决策轮不进入回答评分或整轮耗时。
- **办理测试覆盖率**按会话组和业务类型合并。涉及方案、理赔、工单三类目标，只有方案要求办理，覆盖 1/3。**办理完成率**仅统计要求办理的流程，有对应回执才算完成，本次为 1/1。接口回执无法证明数据库状态、实际承保或资金到账。
- **可复现性**从 v2 起保存题库快照、选中题号、Git 提交与源码变更状态、源码和显式模型配置的 SHA-256。评分优先使用运行目录的快照，指纹不符会停止。旧归档按题号、问题、会话组、轮次和类别核对。运行信息仅反映采集端可见的文件与配置，无法证明远程服务使用了相同版本。

新采集会消耗模型额度并在演示账号下创建业务数据。确认逻辑、归档内容及运行条件见[脚本说明](../../agentService/scripts/README.md#分组多轮端到端回答评测)。

## 已知评测边界

- RAG 评测衡量的是给定 `product_id` 下的父块证据命中与延迟，**不直接等价于端到端回答准确率或引用语义蕴含**。
- 端到端 30 轮主基准中的 12 道条款题全部与检索题库重合，只涉及 4 款产品；扩展集 `e2e-multiturn-20261214-150518-pooled` 已覆盖 84 组 150 轮，但尚无全量人工标注。
- `eval_judge.py` 当前默认与被测系统同源使用 `deepseek-v4.1-flash`，存在同源偏置风险，尚未完成人工抽检一致率或跨模型裁判验证；`2026-12-23` 在线复测为 4 轮 + 6 轮小样本，不等价于全量分布。
- `RAG_ENABLE_RERANK=false` 时使用 Milvus 内置 RRF 融合；当单产品父块超过 100 触发多批查询（当前主力产品 `id=1~6` 为 237–342 个）时，批内 RRF 排名分数跨批不严格可比（低优先级局限，长期可通过单字段版本过滤消除分批）。
- **不同 embedding 配置下指标不可直接对比**：2026-12-02 归档运行使用 `ollama` / `qwen3-embedding8:latest`（4096 维）与 collection `insurance_qwen3_embedding_v1`；2026-12-12 / 12-14 / 12-23 重跑使用 DashScope `qwen3.7-text-embedding-flash` 与 collection `insurance_collection`。归档中 `dense` hit@1 仅 `0.4667`、需重排才达 `1.0`；当前配置下 `hybrid`（RRF）无需重排即 `1.0`，可通过 `RAG_ENABLE_RERANK` 按需切换。
