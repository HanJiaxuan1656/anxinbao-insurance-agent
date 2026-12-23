# 架构细节、关键实现与 API 清单

> 本文承接自根目录 [README.md](../README.md)，包含完整的 API 端点表、核心业务闭环设计说明与评测复现详情。发布顺序与工程改造验证见 [engineering-validation.md](engineering-validation.md)。

## API 概览

所有接口均以 `/api/v1` 为前缀；除健康检查、登录注册与产品浏览接口外，其余受保护接口需通过 `Authorization: Bearer <token>` 传递访问令牌。客服工作台接口支持员工/管理员角色 Bearer JWT 或请求头 `X-Agent-Key: <AGENT_TICKET_KEY>`。

| 方法 | 路径 | 认证 | 说明 |
| --- | --- | --- | --- |
| GET | `/health` | 公开 | 进程存活检查 |
| GET | `/ready` | 公开 | 核心表及读取权限检查，失败返回 503 |
| GET | `/api/v1/capabilities` | 公开 | 当前进程对话与检索能力状态 |
| POST | `/api/v1/auth/register` | 公开 | 注册新账号并返回访问令牌 |
| POST | `/api/v1/auth/login` | 公开 | 用户名或邮箱登录；可选 `login_type`（`auto` / `username` / `email`），歧义返回 409 |
| POST | `/api/v1/auth/logout` | Bearer | 递增 `token_version` 撤销已签发令牌 |
| GET | `/api/v1/auth/me` | Bearer | 查询当前登录用户信息 |
| GET | `/api/v1/products` | 公开 | 产品列表（可按 `category` 过滤） |
| GET | `/api/v1/products/candidates` | 公开 | 推荐候选产品，按险种、保费和可选周岁 `insured_age` 筛选 |
| GET | `/api/v1/products/{product_id}` | 公开 | 在售产品详情 |
| GET | `/api/v1/products/{product_id}/pricing-schema` | 公开 | 动态保费试算表单结构与默认值 |
| POST | `/api/v1/quotes` | Bearer | 执行动态保费试算并生成报价单 |
| GET | `/api/v1/quotes/{quote_id}` | Bearer | 查询当前用户名下试算报价单详情 |
| POST | `/api/v1/chat-threads` | Bearer | 创建会话 |
| GET | `/api/v1/chat-threads` | Bearer | 当前用户会话列表 |
| PATCH | `/api/v1/chat-threads/{thread_id}` | Bearer | 重命名会话 |
| DELETE | `/api/v1/chat-threads/{thread_id}` | Bearer | 单事务原子删除会话与检查点历史 |
| GET | `/api/v1/chat-threads/{thread_id}/messages` | Bearer | 会话历史（含引用与待确认卡片） |
| GET | `/api/v1/insurance-plans` | Bearer | 当前用户保险方案列表与明细状态 |
| GET | `/api/v1/insurance-plans/{plan_id}` | Bearer | 指定保险方案详情 |
| DELETE | `/api/v1/insurance-plans/{plan_id}` | Bearer | 删除未投保方案（含投保记录返回 409） |
| GET | `/api/v1/policies` | Bearer | 当前用户保单列表 |
| GET | `/api/v1/policies/{policy_id}` | Bearer | 指定保单详情 |
| GET | `/api/v1/orders` | Bearer | 当前用户订单列表 |
| POST | `/api/v1/orders` | Bearer | 校验试算单、告知与核保规则，幂等创建待支付订单 |
| GET | `/api/v1/orders/{order_id}` | Bearer | 指定订单详情 |
| POST | `/api/v1/orders/{order_id}/pay` | Bearer | 模拟支付确认、签发保单并联动方案状态 |
| POST | `/api/v1/orders/{order_id}/cancel` | Bearer | 取消本人待支付订单，释放关联明细 |
| GET | `/api/v1/claims` | Bearer | 当前用户理赔记录列表 |
| GET | `/api/v1/claims/{claim_id}` | Bearer | 指定理赔案件详情 |
| POST | `/api/v1/claims` | Bearer | 提交理赔申请（必传 `client_request_id`） |
| GET | `/api/v1/agent/claims` | 工作台鉴权 | 审核端查看全部用户理赔案件 |
| PATCH | `/api/v1/agent/claims/{claim_id}` | 工作台鉴权 | 必传 `expected_updated_at`，推进状态、核定金额与填写审核意见 |
| POST | `/api/v1/human-tickets` | Bearer | 按 `thread_id` + `draft_id` 幂等创建人工服务工单 |
| GET | `/api/v1/human-tickets` | Bearer | 当前用户人工服务工单列表（脱敏） |
| GET | `/api/v1/human-tickets/{ticket_id}` | Bearer | 指定人工服务工单详情（脱敏） |
| GET | `/api/v1/agent/human-tickets` | 工作台鉴权 | 客服查看全部用户工单 |
| PATCH | `/api/v1/agent/human-tickets/{ticket_id}` | 工作台鉴权 | 必传 `expected_updated_at`，更新状态与处理备注（`escalated` 备注必填） |
| POST | `/api/v1/chat` | Bearer | 发送消息 / 提交确认决策（SSE 流式响应） |

产品、会话、方案、保单、订单、理赔、人工工单及两个工作台列表均额外提供 `/page` 分页端点（`page` 从 1 起，`page_size` 取 1~100），响应统一为 `{ items, page, page_size, total }`。

`/api/v1/chat` 的 SSE 事件类型：`message`（回答文本）、`additional_info`（条款引用来源）、`interrupt`（`plan_confirm` / `claim_confirm` / `handoff_confirm`）、`error`、`done`，以及 `: ping` 心跳。

---

## 关键实现说明

### 1. 意图路由

`route_node` 优先拦截明确要求代为投保、下单、支付或出单的指令，交由 `purchase_guidance` 给出固定说明。其余消息结合上一轮工作流与最近一条可展示 AI 回复，按以下顺序分发：

1. 正则完整匹配“你好 / 谢谢 / 再见”等寒暄 → 直接返回固定文案并跳到 END，不调用模型、不计入闲聊次数。
2. 其余消息调用 LLM 并通过 `with_structured_output(RouteResult)` 输出 `intent + reason`，再用 `Command(goto=intent)` 分发。

### 2. 方案确认、重做与删除保护

`save_insurance_plan` 只把方案写入统一草稿槽位 `pending_draft`，不直接写库。父图进入 `validate_plan` 校验产品存在性、在售状态与名称/险种一致性并签发 `draft_id`，校验通过后在 `confirm_plan` 通过 `interrupt` 暂停等待用户决策（`approve` / `reject` / `discard`）：

- **approve**：以 `(thread_id, draft_id)` 为主键写入 `insurance_plan_confirmations`，同事务提交回执、方案和明细，重放确认返回原方案编号。
- **reject**：清空草稿并携带调整原因跳回推荐子图重新检索推荐。
- **discard**：清空草稿直接结束本轮。
- 中断放在父图独立节点而非工具内部，防止恢复时重放整个 ReAct 循环。确认卡片展示期间若用户直接发送新消息，`route` 节点清空残留草稿。
- `update_insurance_plan` / `delete_insurance_plan` 同样经 `plan_confirm` 确认后锁定目标清单并核对版本；仅当主方案与全部明细均为 `uninsured` 且无关联待支付订单时允许删除。

### 3. 报价、核保与交易一致性

- 三层试算策略：`table`（费率表精确查表）→ `mock_adapter`（适配器规则）→ `demo_formula`（险种演示公式），覆盖 48 款产品。
- 核保按北京时间自然日核对周岁，交叉比对身份证与填写出生日期；按性别定价产品校验性别与核验来源；需健康告知的产品异常时返回 `UNDERWRITING_MANUAL_REVIEW_REQUIRED` 引导转人工核保复议，不生成待支付订单。
- 直投和方案投保共用报价；同一报价最多关联一笔未取消订单。下单、支付与取消均在同一事务内联动方案与明细状态，并校验幂等指纹与状态白名单。

| 操作 | 订单 | 对应方案明细 | 主方案 |
| --- | --- | --- | --- |
| 核保通过并下单 | `pending_payment` | `applying` | `applying` |
| 取消待支付订单 | `cancelled` | 无其他待支付订单时恢复 `uninsured` | 全部明细未投保时恢复 `uninsured` |
| 模拟支付成功 | `completed` | `insured` | 全部明细已投保为 `insured`，否则为 `applying` |

### 4. 智能理赔与转人工闭环

- **智能理赔**：`claim` 子图可查询保单与理赔进度、带 `[ref-xxx]` 引用回答条款责任与材料、收集 `save_claim_draft` 草稿；父图 `validate_claim` 核验保单归属与保障期（已到期保单补报须提供保障期内 `incident_at`），`confirm_claim` 展示可编辑确认卡，确认后按 `(thread_id, draft_id)` 幂等落库。后台审核遵循 `submitted → reviewing → approved / rejected → paid` 状态机并要求 `expected_updated_at` 乐观锁。
- **转人工工单**：`human_handoff` 子图收集姓名、有效电话、第一人称诉求与分类，经 `validate_handoff` / `confirm_handoff` 六字段可编辑确认卡后按 `(thread_id, draft_id)` 幂等建单，用户端脱敏展示，工作台支持 6 种状态流转与 `expected_updated_at` 并发保护。

### 5. 引用双通道与历史裁剪

- **首轮条款问答**：意图路由不变。在顾问子图预取画像之前，[ClauseFastPath](../agentService/app/agents/clause_fast_path.py) 只接管白名单问句，且名称必须唯一匹配在售产品全名。程序调用原有名称解析、条款查询工具，未绑定工具的顾问模型仅生成一次回答。检索为空或失败时不进入生成。短链路不标记画像已读，后续普通咨询仍会预取画像。多轮、混合业务与内部重试保留原流程。
- **金额检查**：两条路径共用 `guarded`。收到本轮条款原文后，SSE 暂缓后续正文，等引用和可识别的医疗金额通过检查再发送最终文本。原文仍可即时展示。该规则不能判断完整合同语义。
- **实时通道**：工具内 `get_stream_writer()` → `astream(stream_mode=["messages","custom"], subgraphs=True)` → SSE `additional_info`。
- **持久通道**：图内收尾中间件按本轮最终 `AIMessage.id` 写入 `State.additional_info`（`merge_additional_info` 受 `LLM_MAX_ADDITIONAL_INFO_ENTRIES` 默认 200 条上限保护）→ checkpointer 持久化。
- **送模前裁剪**：`build_dialogue_context` 按完整用户轮次与字符预算（`LLM_MAX_HISTORY_TURNS` 默认 12、`LLM_MAX_HISTORY_CHARS` 默认 24000）从新到旧裁剪旧历史，始终保留当前轮次工具链与内部重试提示，同时**不删除检查点里的展示历史**。

### 6. 并发与一致性

- **理赔恢复**：`(thread_id, draft_id)` 相同，先核验归属，再比较保单、出险说明、按分格式化的申请金额和 UTC 出险时间。相同申请返回原案件和实际审核状态，内容不同提示核对原记录。旧草稿没有指纹时比较原始字段，不能拿审核后的核定金额代替申请金额。唯一索引冲突后重查也执行相同校验。
- 每个聊天请求持有 PostgreSQL session 级 `advisory lock`（独立连接池，上限由 `DB_COORDINATION_POOL_SIZE` 控制），取消时通过 `CancelScope(shield=True)` 保证连接关闭或丢弃脏连接。
- checkpointer 使用独立懒创建连接池（`DB_CHECKPOINT_POOL_MIN_SIZE` / `DB_CHECKPOINT_POOL_MAX_SIZE`），删除会话在单事务内 `FOR UPDATE` + `adelete_thread` + 删除业务行原子完成。
- 登录/注册/聊天限流器与 LLM 异常冷却开关当前位于进程内，默认单 worker（`--workers 1`）；扩容多实例前需外置共享存储并配置 `RATE_LIMIT_TRUSTED_PROXIES`。

### 7. 分层边界与模型超时

- 通用缓存下沉至 `app/infra/cache.py`，产品缓存归属 `app/modules/product/cache.py`，共享操作员契约位于 `app/common/operator.py`，前置过滤工具位于 `app/common/text_filters.py`；Agent 依赖通过 `app/agents/dependencies.py` 的 `ContextVar` 作用域显式注入，消除生产测试桩分支。
- `app/core/llm.py` 对百炼通道（`ChatDeepSeek`）设置 `request_timeout`、`stream_chunk_timeout`、`max_retries`，对 `ChatOllama` 通过 `client_kwargs` / `async_client_kwargs` 透传 httpx 超时；离线条款整理单独传入 `RAG_PARSE_TIMEOUT`。
- 架构边界与 Schema 漂移分别由 `tests/test_architecture_boundaries.py` 与 `scripts/check_schema_drift.py`（校验表/列/归一化类型/非空/外键/全表唯一性）在 CI 守护。

---

## 量化评测复现与口径说明

详细报告与逐题数据见 [`docs/evaluation/README.md`](evaluation/README.md) 及 [`e2e-multiturn-report.md`](evaluation/e2e-multiturn-report.md)：

```bash
cd agentService
python scripts/eval_rag.py --offline   # 无网重算 120 条归档记录，误差 0
python scripts/eval_rag.py --live      # 在当前知识库重跑四模式
python scripts/eval_e2e.py --score     # 离线重算多轮端到端评测
```

- **RAG 检索（2026-12-02 归档基准，30 题 / 10 份 PDF，Ollama embedding）**：`dense` hit@1 `0.4667`、`bm25` `0.7333`、`hybrid` `0.6333`（hit@3 `0.9667`）、`hybrid_rerank` hit@1 `1.0000`（p50 / p95 `493.71 / 882.74 ms`）。
- **RAG 在线复跑（2026-12-23 本地实测，DashScope embedding）**：`dense` `0.9667`、`bm25` `0.8667`、`hybrid` **`1.0000`**（p50 / p95 `697.09 / 1076.43 ms`）、`hybrid_rerank` **`1.0000`**（p50 / p95 `1118.16 / 1612.46 ms`）；可通过 `RAG_ENABLE_RERANK` 切换远程重排与 Milvus 内置 RRF。因 embedding 与 collection 不同，与 2026-12-02 归档不可直接对比。
- **多轮端到端（2026-12-14 归档，20 组 30 轮）**：**29/30** 通过（`mt-016` 将保存推荐方案误述为确认投保），整轮耗时 P50 / P95 为 `10.98 / 16.97 s`。
- **扩展隔离集基线（2026-12-14 归档，84 组 150 轮）**：事实覆盖 `164/166（98.80%）`、有效引用 `101/104（97.12%）`、跨产品对比 `9/9`、办理完成 `4/5`，整轮 P50 `10.76s`（修复前基线，无人工标注）。
- **P0/P1 修复与重排开关对照（2026-12-23 本地小样本）**：`ext-limits`（4 轮）从 `0/7 → 7/7` 事实、`0/4 → 4/4` 引用、`2 → 0` 错误、P50 `22.93s → 9.54s`；`ext-eng-1~6` 关闭重排后工具 P50 `1242.56 → 662.11ms`（`-46.7%`），整轮 `10.00s → 9.81s`（LLM 约占 88%）。详见 [`docs/evaluation/README.md`](evaluation/README.md)。以上复核为程序机检 + 同源 LLM Judge / AI 辅助初判，并非人工金标准。
