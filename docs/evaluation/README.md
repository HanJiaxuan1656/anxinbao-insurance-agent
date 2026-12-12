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
| [`results/`](results/) | 逐题原始检索记录与运行元数据 | 2026-12-02 归档运行（120 条记录 + `report.json` + `run.json`）与 2026-12-12 当前配置重跑结果，指标由 `scripts/eval_rag.py` 重算生成。 |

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

## 已知评测边界

- RAG 评测衡量的是给定 `product_id` 下的父块证据命中与延迟，**不直接等价于端到端回答准确率或引用语义蕴含**。
- 消融实验为 12 题小样本架构对照，用于验证单推荐子图与三角色拆分在引文一致性和成本上的取舍。
- 随着后续新增理赔子图与动态保费试算闭环，全链路线上端到端任务成功率仍需在真实运行环境进一步补充自动化评测。
- **两次运行配置不同，指标不可直接对比**：2026-12-02 归档运行使用 `ollama` / `qwen3-embedding8:latest`（4096 维）与 collection `insurance_qwen3_embedding_v1`；2026-12-12 重跑使用当前生产的 DashScope `qwen3.7-text-embedding-flash` 与 collection `insurance_collection`。归档运行中 `dense` hit@1 仅 `0.4667`、需重排才达 `1.0`；当前配置下 `dense` 已达 `0.9667`、`hybrid` 无需重排即 `1.0`，语义重排只增加延迟。这说明「是否需要重排」取决于 embedding 质量，不能把归档报告的相对优劣外推到当前配置。
