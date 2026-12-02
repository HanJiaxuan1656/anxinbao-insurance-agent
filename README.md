# 安心保 · 保险智能顾问系统

一个基于 **FastAPI + LangGraph + RAG** 的保险咨询应用。用户可以用自然语言咨询保险产品、获取带条款引用的回答、让 AI 搭配保险方案，并在保存前人工确认或填写调整意见重新推荐。

后端采用父图分发与闲聊、方案推荐、人工服务收集子图的多智能体编排，推荐路径进一步拆为方案顾问、只读产品研究员、独立复核员三类 Agent 的协作流程；检索侧使用 Milvus 稠密 + 稀疏混合检索与语义重排，回答引用绑定未经 LLM 改写的 PDF 文本、物理页号和文件 SHA-256。前端为 React + TypeScript + Vite，通过 SSE 实时渲染流式回答、引用角标、方案确认与人工服务工单卡片。

> 本项目为学习与展示用途的完整工程实现，不是商业保险销售系统。产品与条款数据仅用于演示。

## 功能演示

### 1. 保险产品浏览

按医疗险 / 重疾险 / 寿险 / 意外险分类筛选，展示承保公司、适用人群、保障要点与年缴保费参考。

![保险产品列表](docs/images/01-product-catalog.png)

### 2. 智能咨询与方案推荐

用户用自然语言说明需求，顾问会先询问缺失信息（被保人、险种、预算、社保情况），再检索候选产品生成方案草稿，弹出确认卡片而非直接写库；确认保存后会推送带“去投保”入口的方案卡片，支持继续进入投保流程并同步各产品投保状态（`uninsured` → `applying` → `insured`）。

![咨询与方案确认](docs/images/02-chat-and-confirm.png)

### 3. 拒绝或取消方案

用户在确认卡片选择「继续调整」并填写原因（例如"再加一个意外险"），系统会把该原因作为新的修改诉求，重新检索候选产品、生成新的方案草稿并再次确认——不会沿用被拒绝的旧方案；也可以选择「暂不生成方案」直接取消草稿，或直接输入新问题覆盖未处理的旧草稿。

![取消后重新推荐](docs/images/03-reject-and-recommend.png)

### 4. 条款问答与逐句引用

询问具体产品的条款（如"达尔文12号的等待期是多久"），系统会检索该产品的条款、重排后作答，每个事实陈述后带 `[1]` `[2]` 引用标记，回答下方列出对应的条款来源文件。

![条款问答与引用](docs/images/04-clause-citation.png)

点击引用标记会打开抽屉，以纯文本展示完整物理页原文、PDF 物理页号，并提供打开对应原始 PDF 页的链接。物理页从 1 开始，包含封面和目录，与 PDF 内印刷页脚可能不同。缺少新原文身份的旧引用仅供历史查看，不能继续支持推荐。

![引用详情抽屉](docs/images/05-citation-detail.png)

## 核心特性

- **多智能体编排**：LangGraph 父图负责路由、推荐重做与两种独立确认，闲聊、方案推荐和人工服务信息收集各自使用子图；推荐路径再由方案顾问、只读产品研究员、只读独立复核员三类 Agent 协作，经确定性校验与逐条主张复核后才生成可确认草稿，详见 [三 Agent 协作流程](docs/multi-agent-workflow.md)；两级意图识别（正则匹配寒暄省 token + LLM 结构化输出意图）。
- **Human-in-the-loop**：方案保存前通过 `interrupt` 暂停等待用户决策（确认保存 / 继续调整 / 暂不生成方案）；拒绝时携带原因跳回推荐节点重做，确认通过才写库并推送方案卡片。
- **人工服务工单**：用户必须提供具体问题和回拨手机号，确认后幂等创建工单；客服通过受 Bearer token 保护的 `/operator` 工作台查看完整联系方式、人工拨号并记录联系结果与跟进安排，普通用户侧仍只返回脱敏号码。未接通或仍需处理的工单继续跟进；用户撤回、问题解决和待客服代表接手分别记录，工作台不再提供含糊的“关闭工单”操作。完整演示见 [转人工说明](docs/demo-human-handoff.md)。
- **RAG 全链路**：pypdf 固定版本逐物理页提取原文并按文件 SHA-256 归档 → 每页一个权威父块、页内切分子块 → Milvus 混合检索（稠密向量 + BM25 稀疏向量）→ DashScope 语义重排 → 回 PostgreSQL 核对活动修订并取原文父块。默认导入只使用 pypdf 原文提取与 Embedding。
- **逐句引用溯源**：工具层为原文页分配独立 `ref-*` 编号，来源携带 PDF 文件哈希、物理页号和原文页哈希；流结束后按本轮最终 `AIMessage.id` 写入 State，由 checkpointer 持久化。原始文件经哈希校验后由 `/api/v1/clauses/<sha>/pdf` 提供，详见 [PDF 原文溯源](docs/pdf-original-provenance.md)。
- **并发一致性**：PostgreSQL advisory lock 实现跨 worker 的同会话互斥；checkpointer 独立连接池避免长 SSE 占满业务池；会话删除在单事务内完成；前端切换会话或主动停止时通过 `AbortController` 中止在途请求。
- **流式体验**：SSE 双事件通道（回答文本 + `additional_info` 结构化数据），15 秒心跳、断连兜底持久化，中断恢复时推送确认卡片。

### 实测检索效果

30 题四路对照，120 次请求，0 错误 0 缺失。同环境同参数，k=5、fetch_k=10：

| 模式 | hit@1 | hit@5 | MRR@5 | p50 ms |
| --- | ---: | ---: | ---: | ---: |
| dense | 0.4667 | 0.9000 | 0.6272 | 105.13 |
| bm25 | 0.7333 | 1.0000 | 0.8472 | 60.69 |
| hybrid (RRF) | 0.6333 | 0.9667 | 0.7722 | 69.04 |
| **hybrid_rerank** | **1.0000** | **1.0000** | **1.0000** | 493.71 |

BM25 在条款问句上优于稠密向量，RRF 融合稀释了稀疏排序；模型重排把 hit@1 提升到 1.0000，代价是 p50 约 8.1 倍。据此按 query 类型路由：数字/期限/条款号类走 BM25，语义模糊类才启用混合检索加重排。三 Agent 架构消融的结论与按任务复杂度路由的决策见 [三 Agent 消融实验](docs/agent-ablation.md)。30 题由 AI 逐题语义复核并校验 PDF SHA-256 与物理页，不是人工金标准；完整口径与复现步骤见 [RAG 检索评测](docs/rag-evaluation.md)，面试速览见 [INTERVIEW.md](INTERVIEW.md)。

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 | React 18 + TypeScript + Vite 6 + Ant Design 5 |
| 网关 | Nginx（生产反代 `/api`） |
| 服务 | FastAPI + Uvicorn（异步） |
| Agent | LangGraph 1.x / LangChain 1.5（父图 + `create_agent` 子图 + 中间件 + `interrupt`） |
| RAG | pypdf 7.0.1（原文页提取）、Milvus 3.0（向量检索）、Ollama / DashScope 双通道 Embedding、DashScope Rerank（Milvus 服务端） |
| 数据 | PostgreSQL 16（业务表 + LangGraph checkpointer + 父块） |
| 基础设施 | 独立部署的 PostgreSQL 与 Milvus（可选 Attu / MinIO） |
| 语言 | Python 3.11+（推荐 3.12）、Node.js 18.18+（开发与构建）；Node.js 22.7+（运行前端测试） |

## 系统架构

```mermaid
flowchart TB
    FE[React 前端] -->|SSE /api/v1/chat| API[FastAPI]
    API --> ORCH[LangGraph<br/>父图编排]
    ORCH --> ROUTE[route<br/>意图路由]
    ROUTE --> CHAT[chitchat 子图]
    ROUTE --> ADV[方案顾问<br/>recommendation_plan 子图]
    ROUTE --> HANDOFF[human_handoff 子图<br/>收集服务信息]
    HANDOFF --> HC[confirm_handoff<br/>中断确认]
    HC -->|approve / 幂等| DB
    HC -->|reject + 反馈| HANDOFF
    ROUTE --> OTHER[claim / fallback 占位]
    ADV -->|ResearchRequest| RES[只读产品研究员]
    ADV -->|PlanProposal| REV[只读独立复核员]
    RES --> TOOLS[候选产品 / 条款查询工具]
    REV --> TOOLS
    ADV --> CONF[confirm_plan<br/>中断确认]
    CONF -->|approve| DB
    CONF -->|reject + 原因| ADV
    TOOLS --> RET[retriever<br/>混合检索 + 重排]
    RET --> MIL[Milvus 向量库]
    RET --> PG1[(PostgreSQL<br/>父块)]
    API --> DB[(PostgreSQL<br/>业务表 + checkpointer)]
```

推荐子图内部的三 Agent 协作、逐条主张复核、事实台账与版本封印见 [三 Agent 协作流程](docs/multi-agent-workflow.md)。

主图节点流转：

```
START → route →┬→ chitchat ────────────────→ END
               ├→ recommendation_plan ─┬→ confirm_plan → END
               │                       └→ END（无草稿）
               ├→ human_handoff ──────┬→ confirm_handoff → END
               │                      └→ END（等待补充信息）
               ├→ claim / fallback → END
               └→ retry_recommendation → recommendation_plan（拒绝后模型未调用工具时补推）
```

## 目录结构

```
hm-insurance/
├── agentService/                 # 后端
│   ├── app/
│   │   ├── agents/               # LangGraph 编排核心
│   │   │   ├── orchestrator.py   # 父图：9 节点、条件边、两类确认、重做兜底
│   │   │   ├── intent_router.py  # 两级意图识别
│   │   │   ├── insurance_advisor.py # 方案顾问 + 转人工收集子图
│   │   │   ├── chitchat.py       # 闲聊子图（连续计数 + 阈值引导）
│   │   │   ├── collaboration.py / collaboration_tools.py # 三 Agent 协作状态与两个协作工具
│   │   │   ├── specialists.py    # 只读产品研究员 / 独立复核员
│   │   │   ├── contracts.py / evidence.py / facts.py / source_reuse.py # 契约、逐条证据、事实台账、来源复用重校验
│   │   │   ├── context_window.py # 各入口模型输入预算
│   │   │   ├── tools.py          # 候选、条款、方案、画像与工单草稿工具
│   │   │   ├── middleware.py     # 首轮自动注入用户画像
│   │   │   └── schemas.py        # State / RouteResult / 引用 reducer
│   │   ├── rag/                  # pipeline / retriever / vector_store / repository / pdf_provenance
│   │   ├── evaluation/           # RAG、Agent 工作流、回答质量评测
│   │   ├── modules/              # chat / chat_thread / insurance_plan / human_ticket（含 operator_ 客服台）/ product / clause_document
│   │   ├── infra/                # 数据库连接池、checkpointer、会话锁
│   │   ├── core/                 # 配置、日志、模型通道工厂、异常
│   │   └── main.py               # 应用入口与生命周期
│   ├── scripts/                  # ingest_rag.py 导入；evaluate_rag / agent / answer.py 评测
│   ├── data/raw/kb/              # 原始条款 PDF（演示数据）
│   ├── data/evaluation/          # 评测数据集与来源清单
│   ├── tests/                    # unittest 离线回归测试
│   └── requirements.txt          # 后端运行依赖清单
├── frontend/                     # React 前端
│   ├── src/AdvisorPage.tsx       # 主对话页（消息、确认卡片、引用面板）
│   ├── src/OperatorPage.tsx      # 客服工单工作台（Bearer token）
│   ├── src/WorkflowStagePanel.tsx # 协作阶段事件折叠面板
│   ├── src/planDecision.ts / handoffDecision.ts # 两类确认的判别式类型
│   ├── src/ApplicationPage.tsx   # 投保流程演示页
│   ├── tests/                    # Node 内置测试
│   └── eslint.config.js          # ESLint 扁平配置
├── deploy/postgres/
│   ├── init/                     # 01 业务表 / 02 Agent 表（含工单、活动修订、原文身份）
│   └── migrations/               # V15–V18 增量升级
├── docs/                         # 多智能体、上下文预算、活动修订、PDF 溯源、三套评测、转人工演示
│   ├── superpowers/plans/ 与 specs/ # 实施计划与设计说明
│   └── images/                   # 本文档中的演示截图
├── .superpowers/sdd/             # 转人工实施的 SDD 任务报告与裁决记录
└── README.md
```

## 快速开始

### 前置条件

- Python 3.11+（建议 3.12）与 pip
- Node.js 18.18+ 与 npm（开发、lint 和构建）；运行前端测试需 Node.js 22.7+，因为测试脚本使用 Node 的 `--experimental-transform-types` 参数。
- 已就绪的 PostgreSQL 16（首次启动需执行 `deploy/postgres/init/*.sql` 建表）
- 已就绪的 Milvus 2.6+，并通过 SSH 隧道映射到本机 `127.0.0.1:19530`
- 本地 Ollama 服务（默认通道，需已拉取生成模型与 Qwen3-Embedding-8B；本机导入名为 `qwen3-embedding8:latest`，以 `/api/tags` 返回的 name 为准）；如任一使用点选择 `dashscope`，再准备百炼 API Key。

### 1. 准备基础设施

项目依赖独立运行的共享 PostgreSQL 与 Milvus 服务，不强制依赖本机 Docker：

- **PostgreSQL**：在服务端创建数据库后，执行 `deploy/postgres/init/01-init-biz-schema.sql` 与 `02-init-agent-schema.sql` 建表。
- **已有业务库升级**：全新数据库执行两个 `init` 脚本即可，`01-init-biz-schema.sql` 已包含人工工单与联系记录表。尚未安装转人工表的旧库先执行 V15 再执行 V16；已经执行过 V15 的库只执行 `deploy/postgres/migrations/V16__human_handoff_ticket_events.sql`。迁移保留原工单和历史 `closed` 状态，不会伪造旧联系结果，具体命令见 [转人工说明](docs/demo-human-handoff.md)。
- **条款活动版本与原文升级（V17 → V18）**：已有 Agent 库依次执行 `V17__active_clause_revisions.sql`、`V18__pdf_original_provenance.sql`，已完成 V17 的库只补 V18；随后重新运行 `scripts/ingest_rag.py` 从原始 PDF 发布新修订。迁移保留历史数据和已有指针，不给旧正文补造原文页号或哈希；只有具备完整新原文身份的活动修订可检索，旧确认卡须重新研究生成。全新数据库的 `02-init-agent-schema.sql` 已包含同等结构，Milvus 无需新增字段或重建 schema。步骤与失败边界见 [活动条款版本说明](docs/active-clause-revisions.md)。
- **Milvus**：若 Milvus 运行在远端服务器，可通过 SSH 隧道映射到本地端口：

```bash
ssh -N -L 127.0.0.1:19530:127.0.0.1:19530 <ssh-user>@<server-ip>
```

语义重排凭据由 Milvus 服务端的 `MILVUS_DASHSCOPE_API_KEY` 环境变量提供；应用侧只需在 `.env` 配置 `MILVUS_HOST` 与 `MILVUS_PORT`。

| 服务 | 默认端口 | 说明 |
| --- | --- | --- |
| PostgreSQL | 5432 | 业务表 + checkpointer + 父块 |
| Milvus | 19530 | 向量检索 |
| Attu | 3000 | Milvus 可视化管理界面 |
| MinIO API / Console | 9000 / 9001 | Milvus 对象存储 |

### 2. 配置后端环境变量

在 `agentService/.env` 中填写以下键值（可参考下表）：

| 分组 | 变量 | 说明 | 默认值 |
| --- | --- | --- | --- |
| 应用 | `APP_NAME` | 应用名称（必填） | — |
| 应用 | `APP_HOST` / `APP_PORT` | 监听地址与端口 | `127.0.0.1` / `8001` |
| 应用 | `APP_DEBUG` | 调试模式 | `true` |
| 客服工作台 | `OPERATOR_API_TOKEN` | 客服工作台 Bearer 访问令牌；未配置时客服 API 返回 503，必须替换为仅本地/服务端保存的随机长令牌 | 未配置（关闭客服 API） |
| 日志 | `LOGGING_LEVEL` | DEBUG / INFO / WARNING / ERROR | `INFO` |
| 数据库 | `DB_HOST` / `DB_PORT` | PostgreSQL 地址 | `localhost` / `5432` |
| 数据库 | `DB_NAME` / `DB_USER` / `DB_PASSWORD` | 库名与凭据 | `insurance` / `insurance` / `insurance123` |
| 模型 | `ROUTE_PROVIDER` / `ADVISOR_PROVIDER` / `HANDOFF_PROVIDER` / `RESEARCHER_PROVIDER` / `REVIEWER_PROVIDER` / `CHITCHAT_PROVIDER` / `EVALUATION_PROVIDER` | 意图识别 / 方案顾问 / 转人工收集 / 产品研究员 / 独立复核员 / 闲聊 / 回答评测各自独立指定 `ollama` 或 `dashscope`；**没有全局开关，留空即报错** | `ollama` |
| 模型 | `OLLAMA_MODEL` / `OLLAMA_BASE_URL` / `OLLAMA_REASONING` | Ollama 通道参数 | `qwen3.8` / `http://127.0.0.1:11434` / `false` |
| 模型 | `DASHSCOPE_CHAT_MODEL` | 百炼通道的聊天模型名 | `deepseek-v4.1-flash` |
| 模型 | `DASHSCOPE_API_KEY` / `DASHSCOPE_BASE_URL` | 百炼凭据，**仅当有使用点选 `dashscope` 时才需要**；纯 Ollama 部署可留空 | 空 / 默认兼容端点 |
| 模型 | `MAX_CHITCHAT_COUNT` | 连续闲聊轮次上限 | `5` |
| RAG | `EMBEDDING_PROVIDER` | 向量化通道：`ollama` / `dashscope` | `ollama` |
| RAG | `EMBEDDING_MODEL` | 当前通道下的向量模型名，必须与 Ollama `/api/tags` 的 name 一致；本机 `qwen3-embedding8:latest`，标准标签 `qwen3-embedding:8b`，百炼 `text-embedding-v3` | `qwen3-embedding8:latest` |
| RAG | `EMBEDDING_DIM` | 稠密向量维度，供评测元数据与配置核对；切换 provider 必须重建 collection 并重新导入 | `4096` |
| RAG | `RERANKER_MODEL` | 语义重排模型名（必填） | — |
| RAG | `MILVUS_HOST` / `MILVUS_PORT` | 向量库地址 | `127.0.0.1` / `19530` |
| RAG | `MILVUS_COLLECTION_NAME` | 导入、查询、评测共用的集合名；本地 Qwen3 示例为 `insurance_qwen3_embedding_v1` | `insurance_collection`（兼容默认值） |
| RAG | `RAG_CACHE_DIR` | 原始 PDF 归档根目录；相对路径以 `agentService` 为基准 | `data/cache/rag` |

> **安全提示**：`.env` 含真实密钥，已被 `.gitignore` 忽略，请勿提交到仓库。

**切换 Embedding 通道的代价**：`EMBEDDING_PROVIDER` 决定稠密向量的生成模型。Milvus collection 的 dense 维度在首次建表时固定，本机 `qwen3-embedding8:latest`（Qwen3-Embedding-8B）输出 4096 维，百炼 `text-embedding-v3` 输出 1024 维。本机已预建 4096 维空集合 `insurance_qwen3_embedding_v1`，用 `MILVUS_COLLECTION_NAME` 指向它即可，无需删除旧集合。切换 provider 或模型时同步修改 `EMBEDDING_MODEL` 与 `EMBEDDING_DIM`，将 `MILVUS_COLLECTION_NAME` 指向新集合，保留旧集合并重新执行 `scripts/ingest_rag.py`；即使向量维度相同也不能复用不同模型的旧向量。导入期间暂停对外查询，全部产品导入成功后重启后端读取新配置；活动修订会逐产品更新，只切回旧集合名不能完整回滚。Rerank 由 Milvus 服务端提供，不随此开关变化。

### 3. 安装依赖并启动后端

建议使用虚拟环境，通过 `requirements.txt` 安装后端依赖：

```bash
cd agentService
python -m venv venv
# Windows
venv\Scripts\activate
# macOS / Linux
source venv/bin/activate

pip install -r requirements.txt
```

启动服务：

Windows PowerShell：

```powershell
$env:APP_HOST = "127.0.0.1"
python -m app.main
```

macOS / Linux：

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8001
```

Windows 下请通过 `python -m app.main` 启动；该入口会配置 psycopg 异步连接池需要的 SelectorEventLoop。不要改用通用的 `uvicorn app.main:app` 命令，它默认的 ProactorEventLoop 与 psycopg 异步连接池不兼容。设置 `APP_HOST=127.0.0.1` 让本机演示服务仅监听本机回环地址。

健康检查：<http://127.0.0.1:8001/health> 应返回 `{"status":"ok"}`。

### 4. 导入条款知识库（可选但推荐）

原始条款与费率表 PDF 的版权归各保险公司，不随本仓库分发；条款 PDF 的文件名、SHA-256 与物理页数见 [`agentService/data/evaluation/sources.json`](agentService/data/evaluation/sources.json)。请自行取得原始文件，按清单命名放回 `agentService/data/raw/kb/` 与 `agentService/data/raw/rate_tables/`，然后执行：

```bash
cd agentService
python scripts/ingest_rag.py
```

脚本按产品状态 `active` 从 PDF 字节逐物理页提取原文，校验并归档源文件，以每页一个父块生成子向量；原文页清单与新向量数量全部核验后才切换活动修订。默认路径不调用整篇模型整理，不从旧 Markdown 缓存恢复权威正文。加密 PDF、任一空文本页或提取 warning 会拒绝本次发布，当前没有 OCR 兜底。发布前失败保留原活动版本，发布后旧向量清理失败不回滚。迁移规则见 [活动条款版本说明](docs/active-clause-revisions.md)，导入细节见 [`agentService/scripts/README.md`](agentService/scripts/README.md)。

> 未导入知识库时 API 仍可启动，条款检索会返回空列表；首次导入后无需重启 API。

### 5. 启动前端

```bash
cd frontend
npm install
npm run dev
```

开发服务器默认运行在 <http://127.0.0.1:5173>，`/api` 请求通过 Vite 代理转发到后端。后端地址可在 `frontend/.env` 中配置（参考 `frontend/.env.example`）：

```env
VITE_BACKEND_HOST=127.0.0.1
VITE_BACKEND_PORT=8001
```

登录弹窗已预填演示账号，点击「登录」即可写入前端 localStorage 会话进入 —— 当前身份机制不含服务端鉴权，详见「已知限制」。

## API 概览

所有接口均以 `/api/v1` 为前缀，用户身份通过请求头 `x-user-id` 传递。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查 |
| GET | `/api/v1/products` | 产品列表（可按 `category` 过滤） |
| GET | `/api/v1/products/candidates` | 推荐候选产品（按险种与保费筛选） |
| POST | `/api/v1/chat-threads` | 创建会话 |
| GET | `/api/v1/chat-threads` | 当前用户会话列表 |
| PATCH | `/api/v1/chat-threads/{thread_id}` | 重命名会话 |
| DELETE | `/api/v1/chat-threads/{thread_id}` | 删除会话 |
| GET | `/api/v1/chat-threads/{thread_id}/messages` | 会话历史（含引用与待确认卡片） |
| GET | `/api/v1/insurance-plans/{plan_id}` | 查询指定保险方案详情与明细状态 |
| PATCH | `/api/v1/insurance-plans/{plan_id}/items/{item_id}/insured` | 标记方案内产品已投保并联动主方案状态 |
| POST | `/api/v1/chat` | 发送消息 / 提交确认结果（SSE 流式响应） |
| POST | `/api/v1/human-tickets` | 确认当前服务端工单草稿（JSON 响应，与聊天使用相同确认边界） |
| GET | `/api/v1/human-tickets` | 当前用户工单列表 |
| GET | `/api/v1/human-tickets/{ticket_id}` | 当前用户指定工单及状态 |
| GET | `/api/v1/operator/human-tickets?status=open` | 客服工作台查询工单；需 `Authorization: Bearer <OPERATOR_API_TOKEN>`，客服可查看完整联系电话 |
| PATCH | `/api/v1/operator/human-tickets/{ticket_id}` | 客服接单或重新跟进为 `in_progress`；需客服 Bearer token |
| POST | `/api/v1/operator/human-tickets/{ticket_id}/events` | 追加联系结果、客服备注和下次跟进时间；服务端同步更新工单状态 |

`/api/v1/chat` 的 SSE 事件类型：`message`（回答文本）、`additional_info`（条款引用来源 / 候选产品 / 已保存方案明细 / 人工工单）、`interrupt`（方案或工单确认卡片）、`error`、`done`，另有 `: ping` 心跳。

## 关键实现说明

### 意图路由

`route_node` 先拼接上一轮工作流与最近一条可展示的 AI 回复作为上下文，再做两级识别：

1. 正则完整匹配"你好 / 谢谢 / 再见"等寒暄 → 直接返回固定文案并跳到 END，不调用模型、不进入闲聊子图、不计入闲聊次数；
2. 其余消息调用 LLM 并通过 `with_structured_output(RouteResult)` 输出 `intent + reason`，再用 `Command(goto=intent)` 分发。

### 方案确认与重做

`save_insurance_plan` 先按产品 ID 只读查询数据库，回填权威产品名称、险种并校验产品有效性，再生成带服务端 `_draft_id` 的 `pending_plan` 草稿，不写入业务方案表。父图检测到草稿后进入 `confirm_plan`，`interrupt` 暂停等待用户：

- **approve**：校验草稿后写入 `insurance_plans` 与明细表并实时推送方案产品卡片；若产品无效、下架，或名称/险种在确认期间发生变化，则引导重新推荐和确认；
- **reject**：清空草稿，把原因作为修改诉求跳回推荐子图，重新查询候选产品并生成新草稿；
- **discard**：清空草稿并直接结束本轮，不再重跑推荐或弹出确认卡片；
- 若模型只回复"我将重新查询"而未实际调用工具，`retry_recommendation` 节点会补推明确指令（最多两次），避免会话无成果地结束。

若确认卡片展示期间用户未点击按钮而在输入框直接发出新消息，路由节点会主动清空残留草稿，防止后续普通咨询后重复弹出旧方案卡片。中断放在父图独立节点而非工具内部，是因为工具内 `interrupt` 在恢复时会重放整个 ReAct 循环，导致重复查询与重复生成方案。

确认卡片的顶层 `draft_id` 必须原样随三种决策提交，例如 `decision: {"action": "approve", "draft_id": "<卡片中的32位标识>"}`；拒绝时还需 `reject_reason`。服务端持有会话锁后，先校验当前草稿和待决中断，再启动 SSE。旧卡片、已完成确认及缺失标识的旧版草稿均返回 JSON `409 / STALE_PLAN_DECISION`，不会执行图或追加确认消息。前端失败后读取当前会话历史恢复状态。

升级时需同步更新前后端。旧版未确认卡片没有 `draft_id`，请发送新消息重新生成方案；已有保存方案和历史引用无需迁移。

### 人工服务确认

`prepare_handoff_ticket` 只生成带服务端 `_draft_id` 的 `pending_handoff`，不写工单表。`confirm_handoff` 在父图中断，预览电话和保单号均已脱敏。确认请求必须带 `type: "human_handoff_confirmation"` 及当前 `draft_id`；过期、已完成和跨流程确认在 SSE 开始前返回 JSON 409。修改时携带反馈返回收集子图，取消或发送新问题时清除旧草稿。

确认通过后按 `(thread_id, draft_id)` 唯一键创建或返回已有工单，覆盖业务提交成功但 checkpoint 未写入时的确认节点重放；这项幂等保护不等于允许客户端重复消费已完成的确认卡片，已消费或跨流程的旧确认仍会在 SSE/副作用开始前返回 JSON `409 / STALE_HANDOFF_DECISION`。用户必须提供具体问题和可回拨手机号；姓名、保单号与方便联系时间可选。结果通过 `additional_info.handoff_ticket` 推送并随消息保存，刷新后可恢复卡片。`open` 表示用户已确认、工单已落库并待人工处理。客服在 `/operator` 查看完整联系方式并人工拨打；每次联络可记录未接通、仍需跟进、用户撤回、问题已解决或需要客服代表等结果，并附客服备注和可选下次联系时间。未接通与仍需跟进保持 `in_progress`；用户撤回改为 `withdrawn`；问题解决改为 `resolved`；需要客服代表改为 `pending_representative`，只代表进入待接手队列，不会自动分配或通知。状态变化与联系记录在同一事务提交，客服可在工单时间线中回看记录。旧 `closed` 工单仅作为历史状态保留，不会被推断成用户撤回，也不再提供笼统的关闭操作。未配置 token 时客服 API 返回 503；客服 API 查询需携带 Bearer token，普通用户 GET 接口按用户归属查询且联系方式和保单号仍脱敏。系统不会自动呼叫、发送短信或其他通知，也不保证回电时限，且未接入真实客服代表系统或 CRM。JSON 集成调用使用 `POST /api/v1/human-tickets`，请求只携带当前 `thread_id`、`human_handoff_confirmation` 类型和服务端草稿 `draft_id`，不接受客户端自带工单内容。

### 附加信息与引用的双通道

custom 事件流过即走、不进 State，因此条款引用（`ref-xxx`）与结构化产品/方案卡片（`candidate_products` / `plan_items`）走两条路：

- **实时通道**：工具与确认节点内安全调用 `get_stream_writer()` → `astream(stream_mode=["messages","custom"], subgraphs=True)` 捕获 → 转 SSE `additional_info` → 前端同步渲染可点击角标或方案卡片；
- **持久通道**：流中累积到局部变量 → 流结束后仅按**本轮新产生**的最终 `AIMessage.id` 写入 `State.additional_info`（避免未产出新回复的 `interrupt` 误覆上一轮消息）→ checkpointer 落库 → 刷新后由历史接口按消息 id 恢复。

前端通过正则扫描 `[ref-xxx]` 标记，与来源字典匹配才渲染为角标，未匹配则原样显示文本。
每次条款检索使用独立 UUID 的十进制前缀生成 `ref-纯数字` 标识，避免同一轮多次检索相互覆盖；旧的 `ref-001` 历史引用继续兼容。

### 并发与一致性

- 每个聊天请求持有一个PostgreSQL session 级 advisory lock，跨 worker 互斥同一会话的并发写入；
- 锁使用独立连接，长 SSE 请求不占用业务连接池；请求取消时通过 `CancelScope(shield=True)` 保证锁会话正常关闭；
- 删除会话在 checkpointer 事务内 `SELECT … FOR UPDATE` + `adelete_thread` + 删除业务行，保证原子性。

草稿标识与会话锁防止过期卡片确认和已完成请求重放。人工工单另有业务唯一键，覆盖业务提交后 checkpoint 失败的重放；保险方案尚无相同的业务幂等键，跨该故障窗口重试仍可能重复创建方案。

## 测试与构建

### RAG 检索评测

100 题候选集来自真实条款 PDF，带来源哈希和物理页审计；Dense、BM25、混合 RRF、混合加模型重排四路对比已完成一次 30 题实测，指标与结论见「实测检索效果」及 [`docs/rag-evaluation.md`](docs/rag-evaluation.md)。

```powershell
cd agentService
.\venv\Scripts\python.exe -B scripts/evaluate_rag.py validate --check-sources
```

校验与已有结果重算可离线执行；真实检索实验须显式执行 `run`，会使用数据库、向量库及模型重排服务。候选标签需复核为 `approved` 才能用于正式实验，或显式 `--allow-pending` 生成临时结果。

### Agent 工作流评测

提供独立的离线回归入口，复用真实 LangGraph 与业务接口，并以固定测试替身隔离外部服务，覆盖多智能体研究/独立复核、方案与工单确认、转人工联系结果、引用持久化及访问边界。生成场景通过率、断言通过率、边界分类和本机回归耗时报告：

```powershell
cd agentService
.\venv\Scripts\python.exe -B scripts/evaluate_agent.py validate
$runId = Get-Date -Format 'yyyyMMdd-HHmmss'
.\venv\Scripts\python.exe -B scripts/evaluate_agent.py run --out "output/evaluation/agent-workflows-$runId"
```

`--out` 必须指向新的目录，报告与完整用例见 [`docs/agent-evaluation.md`](docs/agent-evaluation.md)。该评测衡量确定性工作流回归，不代表真实模型回答准确率、线上任务成功率或 token 成本。

### 百炼回答质量评测

另有一组固定条款证据的回答评测：先逐题人工核对问题、PDF 哈希/物理页和评分要点，再将题目标记为已审核；每次最多调用百炼 3 题，不自动重试。回答、引用、耗时和供应商实际返回的 token 用量会保存，由人工评分事实支持、引用质量及条件/例外完整性。当前 10 题均待人工审核，尚无真实模型回答或准确率结果。详细步骤见 [固定证据回答质量评测](docs/answer-evaluation.md)。

### 回归与构建

后端离线回归测试：

```bash
cd agentService
.\venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

测试使用标准库 `unittest`，外部数据库、模型与 Milvus 调用由离线替代对象隔离（部分仓储测试基于内存 SQLite）。覆盖聊天前置校验、SSE 清理、会话互斥、画像注入、方案状态与事务、RAG 失败补偿，以及引用唯一性、草稿权威元数据、旧确认拒绝和真实内存 Checkpointer 的确认闭环。

前端测试使用 Node 内置测试与 `--experimental-transform-types`；前端 lint 和构建使用 Node.js 18.18+。本次验证环境为 Node 22.23.2。

```bash
cd frontend
npm test
npm run lint
npm run build
```

## 已知限制

当前能力仍有以下限制：

- **认证与权限**：身份完全由前端 localStorage 会话与 `x-user-id` 请求头决定，服务端无 JWT 签名校验。生产环境应接入服务端认证与用户隔离。
- **理赔 / 兜底节点**：目前返回固定文案，未接入真实业务系统；理赔申请表下载占位符会显示“理赔申请表下载功能尚未接入”，不会指向不存在的接口。
- **人工服务范围**：已实现本地工单收集、确认、持久化和带 Bearer token 的客服工单工作台，客服可以查看完整联系电话并手动拨打、更新状态；未接入真实客服坐席系统、自动外呼、短信/其他通知或 CRM，也没有回电时限承诺。演示令牌不替代生产级坐席身份、审计和权限管理。
- **评测结果**：RAG 检索有 30 题四路对照结果（hit@1 0.4667–1.0000，p50 60.69–493.71ms），30 题由 AI 逐题复核，不是人工金标准，结果只覆盖检索命中与延迟。三 Agent 消融有 12 题 × 2 组对照结果（结构化合规 1.0 对 0.8333–0.9167，引用编号幻觉 15 条对 0 条，模型调用 7.0 对 3.33），属于架构级对照而非生产父图端到端评测。Agent 工作流评测是离线确定性回归（6/6 场景、10/10 测试通过）；固定证据回答评测的 10 题仍待审核，未产生真实模型回答。回答准确率、生产任务成功率和 token 成本均未评测。
- **原文提取边界**：当前来源绑定 PDF 字节、物理页和未经改写的提取文本，但文本层可能存在阅读顺序、表格行列或字符映射问题；文件/页身份不保证条款语义蕴含、推荐正确、核保或报价。加密、任一空文本页及任何提取 warning 均拒绝发布，OCR 尚未覆盖。
- **历史引用与显示**：新原文页按纯文本保留空白、脚注和标点，不经 Markdown 或脚注改写；缺少原文身份的旧引用仍可历史展示，但不能支持新的研究、复核、复用或确认。

## License

本项目仅用于个人学习与作品展示。条款 PDF 与产品数据的版权归各保险公司所有，请勿用于商业用途。
