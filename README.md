# 安心保 · 保险智能顾问系统

一个基于 **FastAPI + LangGraph + RAG** 的保险咨询与投保演示系统。用户可用自然语言咨询产品、获取带条款原文引用的回答、让 AI 搭配方案并经人工确认保存，并串联动态保费试算、健康告知、核保校验、模拟支付出单、智能理赔与转人工工单闭环。

> 本项目为学习与作品展示用途，非商业保险销售系统。产品 id 1–12 映射 `data/kb/` 下的真实条款 PDF，id 13–48 为虚构公司与演示 Markdown 条款，均不构成真实合同。

## 功能演示

| 模块 | 说明 | 截图 |
| --- | --- | --- |
| 产品浏览 | 48 款产品（医疗 15 / 意外 13 / 重疾 11 / 寿险 9）分类筛选 | [产品列表](docs/images/01-product-catalog.png) |
| 智能推荐与确认 | 追问缺失画像后推荐，经确认卡片人工确认保存 | [咨询与确认](docs/images/02-chat-and-confirm.png) / [动态试算](docs/images/06-premium-quote.png) |
| 拒绝与重做 | 填写调整意见后携带原因重做，不沿用旧草稿 | [取消重推](docs/images/03-reject-and-recommend.png) |
| 条款问答与溯源 | 混合检索 + 语义重排，逐句 `[ref-xxx]` 回溯原文 | [条款引用](docs/images/04-clause-citation.png) / [引用抽屉](docs/images/05-citation-detail.png) |
| 转人工与工单 | 六字段可编辑确认卡，幂等建单与脱敏展示 | [工单确认](docs/images/07-handoff-confirm.png) |
| 客服与理赔工作台 | `/agent/tickets`、`/agent/claims` 独立密钥/角色鉴权与乐观锁流转 | [工单台](docs/images/08-agent-tickets-workbench.png) / [理赔台](docs/images/09-agent-claims-workbench.png) |
| 个人中心 | `/profile` 五类资产统计、电子保单、报案与方案联动投保 | [资产概览](docs/images/10-profile-overview.png) / [方案明细](docs/images/11-profile-plan-detail.png) |

![咨询与方案确认](docs/images/02-chat-and-confirm.png)

## 核心特性

- **只读条款短链路**：首轮明确给出唯一在售产品全名，且只询问等待期、免赔额等标准问题时，程序直接解析产品并检索，顾问模型只负责组织答案。简称、追问、推荐与办理仍走普通工作流。详见[调用链和离线对照](docs/evaluation/README.md#条款短链路对照)。
- **多智能体父子图编排**：14 节点 LangGraph 父图分发至闲聊、方案推荐、理赔、转人工 4 个 `create_agent` 子图，统一收口画像预取、轮次熔断、过渡语清洗、证据校验与图内引用落盘。
- **Human-in-the-loop 与幂等闭环**：方案保存/变更、理赔报案、转人工工单均先经父图 `validate_*` 校验再 `interrupt` 暂停确认，按 `(thread_id, draft_id)` 幂等落库。
- **动态试算与核保事务**：三层试算策略（费率表 / 适配器 / 演示公式）覆盖 48 款产品；下单、取消、支付同事务联动方案明细状态，强校验身份证年龄与健康告知。
- **RAG 全链路与逐句引用**：MinerU + LLM 整理 PDF（`.md` 直入）→ 父子块切分 → Milvus 混合检索（稠密 + BM25，多批按得分全局归并）+ `RAG_ENABLE_RERANK` 可切换 DashScope 重排 / 内置 RRF → `ClauseRefCounter` 防冲突引用双通道持久化。
- **工程健壮性**：Argon2 + JWT（`token_version` 撤销）、PG `advisory lock` 会话互斥、独立懒创建检查点池、在线对话与离线条款整理分层超时、送模前历史窗口裁剪、架构边界单测与 ORM ↔ SQLite/PG 漂移校验。

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 / 网关 | React 18 + TypeScript + Vite 6 + Ant Design 5 / Nginx |
| 后端 / 认证 | FastAPI + Uvicorn / PyJWT + pwdlib (Argon2) |
| Agent / RAG | LangGraph 1.x + LangChain 1.5 / MinerU + Milvus 3.0 + DashScope |
| 数据 / 运行 | PostgreSQL 16（业务表 + checkpointer + 父块）/ Python 3.12, Node.js 18+ |

## 系统架构

```mermaid
flowchart TB
    FE[React 前端] -->|Bearer JWT + SSE /api/v1/chat| API[FastAPI]
    API --> CORE[投保、订单、保单、理赔、个人中心]
    CORE --> DB
    API --> ORCH[LangGraph 父图编排]
    ORCH --> ROUTE[route 意图路由]
    ROUTE --> CHAT[chitchat 子图]
    ROUTE --> ADV[recommendation_plan 子图]
    ROUTE --> CLAIM[claim 理赔子图]
    ROUTE --> HAND[human_handoff 转人工子图]
    ADV --> VAL[validate_plan → confirm_plan 中断确认] --> DB[(PostgreSQL<br/>业务表 + checkpointer)]
    CLAIM --> CVAL[validate_claim → confirm_claim 中断确认] --> DB
    HAND --> HVAL[validate_handoff → confirm_handoff 中断确认] --> DB
    ADV --> RET[retriever 混合检索 + 重排]
    CLAIM --> RET
    RET --> MIL[Milvus 向量库]
    RET --> DB
    API --> AGENT[客服与理赔工作台<br/>X-Agent-Key / RBAC] --> DB
```

核心路由流向与 39 个接口清单、状态机细节见 [架构细节与 API 清单](docs/architecture-details.md)。

## 目录结构

```text
hm-insurance/
├── agentService/             # FastAPI 后端（app/agents、app/modules、app/usecases、app/rag、app/infra、app/core）
│   ├── alembic/              # Alembic 版本迁移链（后续表结构变更单一源头）
│   ├── scripts/              # ingest_rag.py / check_schema_drift.py / eval_rag.py / eval_e2e.py
│   └── tests/                # 500+ 离线 unittest + 隔离 PG 集成测试
├── frontend/                 # React 前端 + Node/React 单元测试 + Nginx 配置
├── deploy/postgres/          # init/*.sql 初始化脚本与已冻结的 V15–V28 历史迁移
├── docs/                     # 架构详情、部署指南、工程验证、评测报告与截图
├── .github/workflows/ci.yml  # 后端回归 + Schema 漂移 + PG 升级/并发 + 前端 lint/test/build
└── docker-compose.yml        # 全栈一键编排（PG + Milvus + RAG 初始化 + 前后端）
```

## 快速开始

### Docker Compose 一键运行

```bash
cp .env.example .env          # 开启百炼对话或条款检索时填入 DASHSCOPE_API_KEY
docker compose up -d --build
```

- 商城与 AI 顾问：<http://localhost:5173>（演示账号 `test` / `test123` 由初始化 SQL 自动导入）
- 客服与理赔工作台：<http://localhost:5173/agent/tickets> / `/agent/claims`（后端 `.env` 配置 `AGENT_TICKET_KEY` 后手工输入，留空返回 503）
- 可选 Milvus 可视化工具：`docker compose --profile tools up -d`（<http://localhost:3000>）
- 查看知识库导入日志：`docker compose logs -f rag-init`（Compose 默认开启 `RAG_PREFER_OPTIMIZED`，复用 `data/optimized/` 免 `MINERU_TOKEN`）

手动本地启动、全量环境变量参考与早期 Docker 复现记录见 [本地部署与复现指南](docs/setup-guide.md)；存量库升级见 [数据库迁移说明](deploy/postgres/migrations/README.md)。

## 量化评测概览

| 评测 | 关键结果 | 口径边界 |
| --- | --- | --- |
| RAG 检索（2026-12-02 归档，Ollama embedding，30 题） | `dense` 0.4667 / `bm25` 0.7333 / `hybrid` 0.6333 / `hybrid_rerank` **1.0000**（p50 493.71ms） | 封闭单章节题库，非人工金标准 |
| RAG 检索（2026-12-23 在线复跑，DashScope embedding，30 题） | `dense` 0.9667 / `bm25` 0.8667 / `hybrid` **1.0000**（p50 697.09ms） / `hybrid_rerank` **1.0000**（p50 1118.16ms） | 本地未入库运行；与 Ollama 配置不可直接比 |
| 多轮端到端（2026-12-14 归档基准，20 组 30 轮） | **29/30** 通过，整轮耗时 P50 / P95 为 10.98 / 16.97s | AI 辅助初判 + 规则复核，无在线门禁 |
| 扩展多轮隔离集（2026-12-14 归档，84 组 150 轮） | 事实覆盖 **164/166（98.80%）** / 引用覆盖 **101/104（97.12%）** / 跨产品对比 **9/9** / 办理完成 **4/5**，P50 **10.76s** | 修复前基线，无人工主观标注（0/150） |
| P0 修复与重排开关复测（2026-12-23 隔离集，4 轮 + 6 轮） | `ext-limits` `0/7 → 7/7` 事实、`0/4 → 4/4` 引用、`2 → 0` 错误、P50 `22.93s → 9.54s`；`ext-eng-1~6` 关重排后工具 P50 **`1242.56 → 662.11ms`（-46.7%）**、整轮 `10.00s → 9.81s`（LLM 约占 88%） | 本地小样本实测 + 同源 LLM Judge，未做人工校准 |

详情与复现命令见 [docs/evaluation/README.md](docs/evaluation/README.md) 与 [docs/architecture-details.md](docs/architecture-details.md#量化评测复现与口径说明)。

## 测试与构建

```bash
# 后端 Schema 漂移校验 + 离线单测
cd agentService
python scripts/check_schema_drift.py --sqlite
python -B -m unittest discover -s tests

# 前端测试 / 检查 / 构建
cd ../frontend
npm test && npm run lint && npm run build
```

后端单测在 `APP_DEBUG=false` 时需要 `JWT_SECRET_KEY`：首次运行前先在 `agentService` 目录执行 `cp .env.example .env`，或自行设置该环境变量。

CI 流水线见 [.github/workflows/ci.yml](.github/workflows/ci.yml)；本地 PostgreSQL 并发集成与迁移验证见 [后端测试说明](agentService/tests/README.md)。

## 已知限制

- **兜底与在线坐席**：`fallback` 返回固定文案；转人工为异步工单回电，不含实时在线坐席会话。
- **真实保司与支付**：支付为站内模拟确认；保司试算采用样例费率表与规则/公式兜底（`data/rate_tables/` 尚未全量批抽取）。
- **单 Worker 进程内状态**：限流器、LLM 冷却开关与 60s 只读目录缓存当前在进程内，默认 `--workers 1`；扩多实例前需引入共享存储并配置 `RATE_LIMIT_TRUSTED_PROXIES`。
- **文档与评测**：详细限制与工程验证见 [engineering-validation.md](docs/engineering-validation.md) 和 [architecture-details.md](docs/architecture-details.md)。

## 文档索引

- [架构细节、关键实现与 API 清单](docs/architecture-details.md)
- [本地部署、环境变量与历史复现记录](docs/setup-guide.md)
- [工程改造与验证记录](docs/engineering-validation.md)
- [数据库迁移说明（V15–V28 归档与 Alembic 单源化）](deploy/postgres/migrations/README.md)
- [评测基准与报告](docs/evaluation/README.md)

## License

本项目仅用于个人学习与作品展示。条款 PDF 与产品数据的版权归各保险公司所有，请勿用于商业用途。
