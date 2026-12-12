# 评测与架构选型记录

本目录归档了项目在架构选型与检索调优阶段（2026-12-02）保留的评测集与实验报告，所有指标均附带口径边界与局限说明。

## 文件清单

| 文件 | 评测对象 | 核心指标与结论 |
| --- | --- | --- |
| [`rag-30-4modes-report.md`](rag-30-4modes-report.md) | 30 题条款检索（`dense` / `bm25` / `hybrid` / `hybrid_rerank`） | `hybrid_rerank` 在 30 题上达到 `hit_rate@1 = 1.0`、`mrr@1 = 1.0`，`p50 / p95` 延迟 `493.71 / 882.74 ms`。 |
| [`rag-review-30-decisions.md`](rag-review-30-decisions.md) | 30 题证据复核记录 | 10 份原 PDF 的 SHA-256、页码与原文定位机检通过，AI 辅助语义复核 30/30 `approved`（非人工金标准）。 |
| [`rag-reviewed-30.jsonl`](rag-reviewed-30.jsonl) | 30 题 RAG 评测基准集 | 含题目、产品 ID、条款文件名、PDF SHA-256 与标准证据页码。 |
| [`ablation-single-vs-multi-agent-report.md`](ablation-single-vs-multi-agent-report.md) | 12 题「三 Agent（研究员+复核员+顾问） vs 单 Agent」消融实验 | `deepseek-v4.1-flash` 实测：单推荐 Agent 引文可核验率 `0.96`（三 Agent 为 `0.80` 且出现 15 次编号幻觉），平均延迟与输入 token 均低于三 Agent 约一半。 |
| [`agent-workflows-regression-report.md`](agent-workflows-regression-report.md) | Agent 工作流确定性离线回归（2026-12-02 基线） | 6 个核心工作流场景、10 项断言 100% 通过（内存替身隔离外部依赖）。 |
| [`e2e-multiturn-30.jsonl`](e2e-multiturn-30.jsonl) | 30 轮分组多轮端到端回答评测基准集 | 按 `session_group` 编成 20 个会话组，同组共享 `thread_id`；判据为 `expect.expected_behavior`。 |
| [`e2e-multiturn-report.md`](e2e-multiturn-report.md) | 真实模型对话分组多轮评测报告 | `deepseek-v4.1-flash` 最新一次采集：答案正确率 `1.0000`（30/30）、任务成功率 `1.0000`（30/30）、引用蕴含支持率 `1.0000`（12/12）、引用角标覆盖率 `1.0000`（12/12）、中断类型匹配率 `0.2500`（1/4），延迟 p50 / p95 `10983.12 / 16972.05 ms`；标注为 AI 辅助初判，非人工金标准。 |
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

脚本 [`agentService/scripts/eval_e2e.py`](../../agentService/scripts/eval_e2e.py) 与 [`e2e-multiturn-30.jsonl`](e2e-multiturn-30.jsonl) 构成采集与重算框架：

```bash
cd agentService
python scripts/eval_e2e.py --self-check                # 合成样例验证计算路径，不代表评测结果
python scripts/eval_e2e.py --collect                  # 真实后端 SSE 分组多轮采集，产生 DashScope 调用成本
python scripts/eval_e2e.py --collect --limit 1        # 单会话组接口验证
python scripts/eval_e2e.py --score                   # 从归档 records.jsonl 重算，无网可跑
python scripts/eval_e2e.py --score --write-report    # 额外写出 docs/evaluation/e2e-multiturn-report.md
```

- 基准集为 30 个基准轮，按 `session_group` 编成 20 个会话组；同组轮次共享 `thread_id`，依赖上文的问法具备真实上下文。12 条条款问答各自独立会话，其余按「推荐 → 方案确认 → 投保 → 支付」、动态试算、理赔、转人工等链路分组。
- `--collect` 用演示账号登录，流式调用 `POST /api/v1/chat`，逐轮落盘回答全文、`additional_info` 中的 `ref-` 编号来源、`interrupt` 事件、延迟与错误。检测到中断时自动发送一次 `approve` 决策确认轮，确认轮落盘但 `scored=false`，不计入指标分母。
- 判据为 `expect.expected_behavior`，即该轮在系统设计中应呈现的行为。标注规则：按 `SYSTEM_PROMPT` 阶段与工具契约做出的信息追问、阶段停留、能力边界声明属于预期行为，判为正确；只有数据齐备却未调用应有工具、给出错误事实或幻觉才计为失败。
- 主观指标由同目录 `annotations.jsonl` 提供，脚本不猜测标注结果；缺失标注时报告写为「无适用样本」。

## 已知评测边界

- RAG 评测衡量的是给定 `product_id` 下的父块证据命中与延迟，**不直接等价于端到端回答准确率或引用语义蕴含**。
- 消融实验为 12 题小样本架构对照，用于验证单推荐子图与三角色拆分在引文一致性和成本上的取舍。
- 分组多轮端到端评测为 30 轮小样本、20 个会话组，标注主体为 AI 辅助初判，非人工金标准；尚未建立自动化在线评估门禁。自动确认轮不计入指标分母，中断匹配率分母仅含声明 `expect.interrupt_type` 的轮次。
- **两次运行配置不同，指标不可直接对比**：2026-12-02 归档运行使用 `ollama` / `qwen3-embedding8:latest`（4096 维）与 collection `insurance_qwen3_embedding_v1`；2026-12-12 重跑使用当前生产的 DashScope `qwen3.7-text-embedding-flash` 与 collection `insurance_collection`。归档运行中 `dense` hit@1 仅 `0.4667`、需重排才达 `1.0`；当前配置下 `dense` 已达 `0.9667`、`hybrid` 无需重排即 `1.0`，语义重排只增加延迟。这说明「是否需要重排」取决于 embedding 质量，不能把归档报告的相对优劣外推到当前配置。
