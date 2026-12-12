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

## 已知评测边界

- RAG 评测衡量的是给定 `product_id` 下的父块证据命中与延迟，**不直接等价于端到端回答准确率或引用语义蕴含**。
- 消融实验为 12 题小样本架构对照，用于验证单推荐子图与三角色拆分在引文一致性和成本上的取舍。
- 随着后续新增理赔子图与动态保费试算闭环，全链路线上端到端任务成功率仍需在真实运行环境进一步补充自动化评测。
