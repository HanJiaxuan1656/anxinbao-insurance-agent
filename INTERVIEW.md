# 安心保 · 面试速览

**一句话主线**：让保险推荐里每句结论都能追到 PDF 物理页，并在写库前必须过用户确认。

## 规模

| 项 | 数量 |
| --- | --- |
| 后端 Python（`agentService/app`） | 8626 行 |
| 前端 TypeScript（`frontend/src`） | 3872 行 |
| 离线回归测试 | 517 个（44 个文件），前端 42 个 |
| 设计文档 | 15 篇 |
| 条款语料 | 10 份条款 PDF + 10 份费率表，331 个物理页 |

技术栈：FastAPI + LangGraph 1.x + PostgreSQL 16（业务表 / checkpointer / 父块）+ Milvus（dense 4096 维 + BM25 sparse）+ pypdf 7.0.1 + React 18 / Vite 6。7 个生成节点各自独立配置 provider（Ollama / 百炼），Embedding 与 Rerank 是独立通道。

## 架构

```mermaid
flowchart TB
  FE[React · SSE] --> API[FastAPI]
  API --> G[LangGraph 父图 · 9 节点]
  G --> R[意图路由：正则寒暄 + LLM 结构化输出]
  R --> C[闲聊子图]
  R --> A[推荐子图 · 方案顾问]
  R --> H[转人工子图]
  A --> RES[只读产品研究员]
  A --> REV[只读独立复核员]
  RES --> T[候选 / 条款只读工具]
  REV --> T
  T --> RET[混合检索 + 重排]
  RET --> MIL[(Milvus)]
  RET --> PG[(PostgreSQL 父块)]
  A --> CONF[confirm_plan · interrupt]
  CONF -->|approve| DB[(业务表)]
  CONF -->|reject + 原因| A
  H --> HC[confirm_handoff · interrupt]
  HC -->|approve / 幂等| DB
```

## 三个能深挖的技术点

### 1. 确认中断放在父图独立节点

**问题**：方案确认需要在工具调用中途暂停等用户点卡片。把 `interrupt` 放进 `save_insurance_plan` 工具内，LangGraph 恢复时会重放整个 ReAct 循环，重复检索、重复生成方案、重复弹卡。

**做法**：工具只生成带服务端 `_draft_id` 的 `pending_plan` 草稿，不写业务表；父图检测到草稿后进入独立 `confirm_plan` 节点再 `interrupt`，恢复时只重放该节点。

**额外约束**：确认卡的 `draft_id` 必须原样回传；过期、已完成、跨流程或缺少标识的旧卡片在 SSE 开始前返回 `409 / STALE_PLAN_DECISION`。approve 前在数据库产品锁所在事务内重新核验全部证据块与原始 PDF 归档字节，堵住展示到保存之间的 TOCTOU 窗口。

### 2. 引用走实时与持久双通道

**问题**：LangGraph custom 事件流流过即走、不进 State，刷新页面后引用会丢。

**做法**：工具层用 `get_stream_writer()` 推 `additional_info` → `astream(stream_mode=["messages","custom"], subgraphs=True)` 捕获 → SSE 实时渲染角标；同时在流中累积到局部变量，流结束后**仅按本轮新产生的最终 `AIMessage.id`** 写入 `State.additional_info` → checkpointer 落库 → 历史接口按消息 id 恢复。按消息 id 写入是为了避免未产出新回复的 `interrupt` 误覆上一轮引用。

**溯源粒度**：每个来源是完整单物理页，带文件 SHA-256、从 1 起的物理页号、页文本 SHA-256、`pdf_text_v1` / `pypdf:7.0.1` 提取器身份，正文未经 LLM 改写。主张的引文必须是该页 `content` 的连续逐字子串，服务端校验后才能进入 EvidenceBundle。

### 3. 三 Agent 权限分离与版本封印

| 角色 | 权限 |
| --- | --- |
| 方案顾问 | 提交 ResearchRequest / PlanProposal，查询画像与已存方案；不直接查条款、不保存方案 |
| 产品研究员 | 仅 `query_candidate_products` / `query_product_clause`，只读，`checkpointer=False` |
| 独立复核员 | 同样只读，对提案所选主张逐条返回 supported / unsupported / needs_info |

顾问不能调 `save_insurance_plan` 绕过协作。只有所选主张全部且恰好被检查、每条 supported、无遗留 issues，代码才接受 PASS。通过后生成 `_draft_id` 与 `review_approval`，封印绑定用户版本、证据版本、提案版本及各自 SHA-256 指纹；用户新要求、证据变更或拒绝返修都会作废旧封印，必须重新研究与复核。

## 实测结果

30 题、四路检索、同环境同参数，120 次请求，0 错误 0 缺失。数据集从 10 份条款 PDF 各取 3 题，覆盖 26 个 category；每题校验 PDF SHA-256、物理页数与证据句页内定位（`issue_count=0`）。

| 模式 | hit@1 | hit@5 | MRR@5 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: |
| dense | 0.4667 | 0.9000 | 0.6272 | 105.13 | 178.10 |
| bm25 | 0.7333 | 1.0000 | 0.8472 | 60.69 | 121.49 |
| hybrid (RRF) | 0.6333 | 0.9667 | 0.7722 | 69.04 | 218.17 |
| hybrid_rerank | **1.0000** | **1.0000** | **1.0000** | 493.71 | 882.74 |

1. BM25 反超 dense：条款问句里数字、期限、产品名、条款术语密集，稀疏精确匹配优于 4096 维稠密向量。
2. RRF 融合稀释了稀疏排序：hybrid 的 hit@1 与 MRR@5 都低于 BM25。
3. 重排提升排序质量而非召回上限：hit@1 相对 BM25 +36.4%、相对 dense +114%，MRR@5 到 1.0000；hit@5 本已 1.0000。代价是 p50 约 8.1 倍。
4. 路由决策：数字、期限、条款号类走 BM25（60ms，hit@5 100%），语义模糊类才启用混合检索加重排。

完整口径与复现步骤见 [RAG 检索评测](docs/rag-evaluation.md)。

## 三 Agent 消融

12 题 × 2 组，真实模型与真实检索，0 运行错误。A 组为研究员、独立复核员、方案顾问三个角色，B 组为单 Agent，同模型、同工具、同答案 schema。

| 指标 | A 三 Agent | B 单 Agent |
| --- | ---: | ---: |
| 预算合规 / 主张覆盖 / 答案完整 | 1.0 / 1.0 / 1.0 | 0.9167 / 0.8333 / 0.9167 |
| 引文可核验率 | 0.8 | 0.96 |
| 引用编号幻觉 | 15 条 | 0 条 |
| 陷阱题拦截 | 3/3 | 3/3 |
| 平均模型调用 | 7.0 | 3.33 |
| p50 延迟 ms | 22562.75 | 11474.56 |

三 Agent 的收益是结构化合规，代价是引用编号在三次转述中失真（15 条格式合法但本轮不存在的 `source_id`）与翻倍成本。结论：按任务复杂度路由，单一产品走单 Agent，多人、多险种或强合规校验才启用三 Agent；所有路径都保留服务端引用重校验。详见 [三 Agent 消融](docs/agent-ablation.md)。

## 高频追问

1. **为什么 LangGraph 而不是自己写状态机**：需要 checkpoint 持久化、`interrupt` / `resume`、父子图嵌套；确认卡片在刷新和 SSE 断连后仍能恢复。
2. **为什么三个 Agent**：权限分离让研究员和复核员不能写库、不能替用户确认；逐条主张复核把「引用存在」和「陈述被支持」分开检查。12 题消融显示三 Agent 让预算、主张覆盖、答案完整三项全部 1.0，单 Agent 分别 0.9167 / 0.8333 / 0.9167；但三 Agent 产生 15 条引用编号幻觉、模型调用 2.1 倍、p50 约 2 倍，所以按题型路由而不是全量启用。详见 [三 Agent 消融](docs/agent-ablation.md)。
3. **拒绝方案后怎么重做**：清空本轮协作产物、保留事实台账和有限来源缓存，带原因跳回推荐节点重新研究、规划和独立复核；旧确认标签页不能批准新版本。
4. **引用会不会是模型编的**：来源由工具层分配，引文必须是原文页连续逐字子串；缺 PDF/页身份的旧引用只能历史展示，不能支持新的研究或确认。
5. **同会话并发写怎么办**：PostgreSQL session 级 advisory lock 跨 worker 互斥；checkpointer 独立连接池，长 SSE 不占业务池；删除会话在单事务内完成。
6. **SSE 断连呢**：15 秒心跳、断连兜底持久化，恢复时按最终消息 id 恢复引用与确认卡片；前端切换会话用 `AbortController` 中止在途请求。
7. **用户中途换了条款版本怎么办**：活动修订 + 版本封印；展示前、确认恢复时、保存前三次重新读取证据块并核对原始 PDF 归档，不一致就拒绝放行。
8. **上下文会不会爆**：顾问按 `ADVISOR_CONTEXT_TOKENS` 预算裁剪临时视图，研究员和复核员用显式任务而非整段历史，不截断当前证据；完整父图 checkpoint 保留。
9. **怎么衡量效果**：30 题四路检索对照 + 517 个离线回归测试（确认闭环、引用持久化、会话互斥、访问边界）。检索命中率不等于回答准确率。
10. **哪里没做好**：服务端无 JWT（身份靠 `x-user-id`）；回答质量评测 10 题未跑；消融只跑 12 题、无重复实验与置信区间；理赔与兜底是固定文案；没有在线 demo；原始条款 PDF 因版权不随仓库分发。

## 边界

- 检索评测只覆盖给定产品的条款问答，30 题复核主体为 AI，`answer_accuracy` / `task_success_rate` / `token_cost` 保持 `null`。
- 消融实验是架构级对照（12 题、单模型、单轮），A 组未运行生产父图与版本封印；结果用于取舍讨论，不作为生产质量承诺。
- 项目为学习与展示用途，无真实核保、报价、客服坐席、自动外呼或 CRM；条款 PDF 与产品数据版权归各保险公司。
- 前端登录为 localStorage 演示会话，服务端无签名校验；`/operator` 用 Bearer token 保护，不替代生产级坐席身份与审计。
