# 安心保 · 保险智能顾问系统

一个基于 **FastAPI + LangGraph + RAG** 的保险咨询应用。用户可以用自然语言咨询保险产品、获取带条款引用的回答、让 AI 搭配保险方案，并在保存前人工确认或填写调整意见重新推荐。

后端采用「父图分发 + 四个子图执行」的多智能体编排，检索侧使用 Milvus 稠密 + 稀疏混合检索与语义重排，回答中的每一处引用都能回溯到原始 PDF 条款片段。前端为 React + TypeScript + Vite，通过 SSE 实时渲染流式回答、引用角标与方案确认卡片。

> 本项目为学习与展示用途的完整工程实现，不是商业保险销售系统。产品与条款数据仅用于演示：id 1-12 的产品映射到 `data/kb/` 下的真实条款 PDF，id 13-48 为虚构公司、虚构产品与演示用简化 Markdown 条款，均不构成任何真实保险产品或正式合同条款。

## 功能演示

### 1. 保险产品浏览

商城共 48 款产品，按真实市场供给分布：医疗险 15 款、意外险 13 款、重疾险 11 款、寿险 9 款，可按分类筛选，展示承保公司、适用人群、保障要点与年缴保费参考。

![保险产品列表](docs/images/01-product-catalog.png)

### 2. 智能咨询与方案推荐

用户用自然语言说明需求，顾问会先询问缺失信息（被保人、险种、预算、社保情况），再用文字列出候选产品与推荐理由并追问是否生成正式方案；用户明确要求后才生成方案草稿、弹出确认卡片而非直接写库，确认保存后写入 `insurance_plans` 与明细表。已保存的方案可在顾问页上方「我的方案」抽屉或商城「个人中心」中查看明细与投保状态、删除未投保方案，或点击「去投保 / 继续投保」进入投保页（从投保页返回顾问页或个人中心时自动展开并同步最新状态）；也可直接从首页产品详情弹窗点击「保费试算」发起单产品试算与投保。投保流程页已打通「动态保费试算 → 客户告知 → 健康告知（异常可一键转人工核保复议）→ 投保人/被保人/受益人核保填单 → 模拟支付确认与电子保单签发」完整闭环。

![咨询与方案确认](docs/images/02-chat-and-confirm.png)

从方案项点击「去投保」进入投保流程页，保费试算按方案画像自动预填参数，并逐项列出保障计划、年龄、社保状态、免赔额与保额的试算乘数；未匹配到专属费率表时按演示公式估算。

![投保流程页动态保费试算](docs/images/06-premium-quote.png)

### 3. 拒绝或取消方案

用户在确认卡片选择「继续调整」并填写原因（例如"再加一个意外险"），系统会把该原因作为新的修改诉求，重新检索候选产品、生成新的方案草稿并再次确认——不会沿用被拒绝的旧方案；也可以选择「暂不生成方案」直接取消草稿，或直接输入新问题覆盖未处理的旧草稿。

![取消后重新推荐](docs/images/03-reject-and-recommend.png)

### 4. 条款问答与逐句引用

询问具体产品的条款（如"达尔文12号的等待期是多久"），系统会检索该产品的条款、重排后作答，每个事实陈述后带 `[1]` `[2]` 引用标记，回答下方列出对应的条款来源文件。

![条款问答与引用](docs/images/04-clause-citation.png)

点击引用标记会打开抽屉，展示条款原文、所属章节路径与来源 PDF，实现逐句可溯源。

![引用详情抽屉](docs/images/05-citation-detail.png)

### 5. 转人工服务与工单确认

用户说「转人工」或提出投诉、纠纷、核保复议、理赔争议时，顾问会结合前文归纳咨询分类与问题描述，追问缺失的姓名和有效联系电话；信息齐全后弹出可编辑的工单确认卡片（咨询类型、联系人、电话、关联保单号、方便回电时间、问题描述），六个字段均可直接在卡片上修改，提交时按会话与草稿 ID 幂等建单。模型自动归纳的问题描述以用户第一人称口吻填写，避免「用户反映…」这类第三人称内部备注。提交后由客服按预留联系方式回电，当前对话不转接在线人工坐席；页面上方「人工工单」抽屉可查看全量状态、客服处理说明、最近处理时间及脱敏后的联系信息。

信息齐全后弹出的工单确认卡片，六个字段可直接编辑，底部提供「确认提交工单」与「暂不提交」两种决策：

![人工服务工单确认卡片](docs/images/07-handoff-confirm.png)

### 6. 客服与理赔工作台

直接访问 `/agent/tickets` 或 `/agent/claims` 打开独立工作台页面（也可从商城进入，不依赖用户登录），输入 `.env` 中配置的 `AGENT_TICKET_KEY` 后进入，顶部可切换「人工工单处理」与「理赔审核工作台」：

- **人工工单处理**：按状态筛选全部用户工单，展示完整手机号与保单号，客服可在处理抽屉里把状态改为待受理 / 处理中 / 电话未接通 / 未解决·向上反馈 / 已解决 / 已关闭并填写处理备注；选择向上反馈时备注必填。
- **理赔审核工作台**：按状态筛选全部用户理赔案件，展示申请人信息、关联保单号、承保产品与险种、申请金额、核定金额与出险说明；审核员可在抽屉中核定赔付金额、填写审核意见/驳回原因并按流转规则推进状态（已提交 → 审核中 → 已通过/已驳回 → 已赔付）。密钥仅存当前标签页的 `sessionStorage`。

人工工单处理列表与状态流转抽屉：

![客服工单处理工作台](docs/images/08-agent-tickets-workbench.png)

理赔审核工作台与核定赔付抽屉：

![理赔审核工作台](docs/images/09-agent-claims-workbench.png)

### 7. 个人中心（保单 / 订单 / 方案 / 理赔 / 工单）

商城首页与顾问页顶栏均提供「个人中心」入口（路由 `/profile`，支持 `?tab=policies|orders|plans|claims|tickets` 同步）。页面展示账户概览与五类记录数量统计，支持查看电子保单与订单详情抽屉、管理已保存方案及跳转投保、查看人工工单处理进度，并可对名下保障中保单报案、补报已到期保单保障期内的事故或查看审核意见与最近审核时间。

个人中心的五类记录统计与保单明细：

![个人中心保单概览](docs/images/10-profile-overview.png)

「我的方案」页签下的方案明细与投保联动：

![个人中心方案明细](docs/images/11-profile-plan-detail.png)

## 核心特性

- **多智能体编排**采用一张包含 14 个节点的 LangGraph 父图。闲聊、方案推荐、理赔和转人工各有一个 Agent 子图。各工作流独立注册节点和连线，方案、理赔和工单分别管理草稿、校验、确认和重试。
- **Human-in-the-loop 与方案管理**：方案保存前先经 `validate_plan` 核对产品库存在性、在售状态与名称/险种一致性并签发草稿 ID，再进入 `confirm_plan` 通过 `interrupt` 暂停等待用户决策（确认保存 / 继续调整 / 暂不生成方案）；拒绝时携带原因跳回推荐节点重做，确认通过才写入 `insurance_plans` 与明细表。顾问页「我的方案」抽屉与「个人中心」统一展示方案及明细投保状态、跳转 `/apply` 完成投保并支持删除未投保方案；前端、接口与 AI 工具统一对已投保（`insured`）和投保中（`applying`）方案实施不可删除保护。下单后关联明细进入投保中，取消后可重新下单。只有模拟支付成功才会签发保单。
- **动态保费试算与完整投保闭环**：`pricing` 模块内置三层试算策略（`table` 费率表精确查表 → `mock_adapter` 适配器规则试算 → `demo_formula` 按险种公式估算），覆盖全部 48 款产品并为推荐子图提供实时算价工具；投保页（`/apply`）串联动态试算、客户告知、健康告知（异常项引导带上下文转人工核保复议）、投保人/被保人/受益人填单与服务端年龄一致性核保、基于 `quote_id` 的幂等建单与模拟支付签发保单（脱敏证件存储），支持单产品直投与方案项联动投保，个人中心支持对 `pending_payment` 订单直接支付或取消。核保年龄由 18 位身份证出生日期与被保人自填出生日期交叉核对后按实际周岁计算，非居民身份证必须填写出生日期，防止以非标准证件号绕过试算年龄校验；费率表的职业范围必须完整覆盖被保人所选类别。建单、支付与取消各自执行幂等键指纹、状态白名单与归属校验，需要健康告知的产品在告知异常时返回 `UNDERWRITING_MANUAL_REVIEW_REQUIRED` 并由前端引导转人工，不生成待支付订单。
- **智能理赔与审核闭环**：`claim` 子图支持在对话中查询名下保单与理赔进度、按保单产品检索条款并带 `[ref-xxx]` 引用回答理赔材料与责任、以及收集关联保单、出险说明和补报所需的出险时间生成草稿（带单轮工具轮次熔断保护）；父图 `validate_claim` 核验保单归属与保障状态并签发草稿 ID，`confirm_claim` 中断展示可编辑理赔确认卡（支持切换保单、填写或修改出险时间、金额与说明）；确认后按 `thread_id + draft_id` 幂等落库创建 `submitted` 案件，并在「个人中心 → 理赔记录」同步展示后续审核结论、审核意见与最近审核时间。
- **转人工工单闭环**：`human_handoff` 子图归纳诉求并收集姓名、有效电话、问题与咨询分类（带单轮工具轮次熔断保护），`validate_handoff` 校验并签发草稿 ID，`confirm_handoff` 中断展示六字段可编辑确认卡（确认提交 / 暂不提交）；确认后按 `thread_id + draft_id` 幂等写入工单，手机号与保单号脱敏返回，前端提供工单抽屉同步查看全部 6 种状态及客服处理说明。
- **客服与理赔工作台（独立密钥）**：`/api/v1/agent/human-tickets` 与 `/api/v1/agent/claims` 仅认请求头 `X-Agent-Key`，与 JWT 登录体系物理隔离；未配置密钥时接口返回 503。人工工单端点返回未脱敏联系方式并支持 6 种状态互改；理赔审核端点支持跨用户筛选、核定赔付金额、必填驳回原因与状态机流转控制（`paid` 终态不可回退）。
- **RAG 全链路**：MinerU 解析 PDF → LLM 整理版式 → 父子块切分 → Milvus 混合检索（稠密向量 + BM25 稀疏向量）→ DashScope 语义重排 → 回 PostgreSQL 取父块组装上下文。另支持 `.md` 演示条款：人工编写的 Markdown 直接作为结构化正文，跳过 PDF 解析与整篇优化，其余切分、入库与检索流程一致。
- **逐句引用溯源**：工具层通过请求级计数器 `ClauseRefCounter` 为同轮多次条款检索分配连续唯一编号（`ref-001`、`ref-002`…），避免多产品对比互相覆盖；流结束后按本轮最终 `AIMessage.id` 写入 State，由 checkpointer 持久化，刷新页面引用不丢失。
- **认证与数据隔离**：提供用户名/邮箱注册与登录，采用 `pwdlib (Argon2)` 加盐哈希存储密码、`PyJWT` 签发 Bearer Token；所有会话、方案与工单接口均在服务端验签并校验 `active` 状态后提取 `user_id`。
- **并发一致性**：PostgreSQL advisory lock 实现跨 worker 的同会话互斥；checkpointer 独立连接池避免长 SSE 占满业务池；会话删除在单事务内完成；前端切换会话或主动停止时通过 `AbortController` 中止在途请求。
- **流式体验**：SSE 双事件通道（回答文本 + `additional_info` 结构化数据），15 秒心跳、断连兜底持久化，中断恢复时推送确认卡片。

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 | React 18 + TypeScript + Vite 6 + Ant Design 5 |
| 网关 | Nginx（生产反代 `/api`） |
| 服务 | FastAPI + Uvicorn（异步） |
| 认证 | PyJWT + pwdlib / Argon2（Bearer JWT 鉴权） |
| Agent | LangGraph 1.x / LangChain 1.5（父图 + `create_agent` 子图 + 中间件 + `interrupt`） |
| RAG | MinerU（PDF 解析，另支持 Markdown 条款直入）、Milvus 3.0（向量检索）、DashScope（Embedding / Rerank / LLM） |
| 数据 | PostgreSQL 16（业务表 + LangGraph checkpointer + 父块） |
| 基础设施 | 独立部署的 PostgreSQL 与 Milvus（可选 Attu / MinIO） |
| 语言 | Python 3.11+（推荐 3.12）、Node.js 18+ |

## 系统架构

核心业务和 AI 工作流由同一 FastAPI 进程提供。服务先验证核心数据库结构与认证配置，再异步初始化对话和检索。无模型密钥时可单独启动前端、后端和 PostgreSQL。详细验收与发布顺序见[工程改造与验证](docs/engineering-validation.md)。

| 接口 | 用途 |
| --- | --- |
| `GET /health` | 进程存活 |
| `GET /ready` | 核心表及读取权限检查，失败返回 503 |
| `GET /api/v1/capabilities` | 当前进程的对话与检索状态，具体产品还需有效清单 |
| `GET /api/v1/products/{product_id}` | 在售产品详情，缺失或下架返回 404 |


```mermaid
flowchart TB
    FE[React 前端] -->|Bearer JWT + SSE /api/v1/chat| API[FastAPI]
    API --> CORE[投保、订单、保单、理赔、个人中心]
    CORE --> DB
    API --> CAP[能力状态与会话入口]
    CAP --> ORCH[LangGraph<br/>父图编排]
    ORCH --> ROUTE[route<br/>意图路由]
    ROUTE --> CHAT[chitchat 子图]
    ROUTE --> ADV[recommendation_plan<br/>子图]
    ROUTE --> CLAIM[claim<br/>智能理赔子图]
    ROUTE --> HAND[human_handoff<br/>转人工子图]
    ROUTE --> GUIDE[purchase_guidance<br/>投保与支付操作说明]
    ROUTE --> OTHER[fallback<br/>兜底回复]
    ADV -->|需补调工具| RETRY[retry_recommendation<br/>提示重新生成草稿]
    RETRY --> ADV
    ADV --> VAL[validate_plan<br/>方案草稿核验]
    VAL --> CONF[confirm_plan<br/>中断确认]
    CONF -->|approve| DB
    CONF -->|reject + 原因| ADV
    CLAIM --> CVAL[validate_claim<br/>理赔草稿核验]
    CVAL --> CCONF[confirm_claim<br/>理赔确认]
    CCONF -->|approve| CLAIMS[(理赔记录)]
    CCONF -->|校验失败| CLAIM
    HAND --> HVAL[validate_handoff<br/>工单草稿核验]
    HVAL --> HCONF[confirm_handoff<br/>工单确认]
    HCONF -->|approve| TICKETS[(人工服务工单)]
    HCONF -->|载荷校验失败| HAND
    ADV --> TOOLS[按依赖状态选择工具]
    CLAIM --> CTOOLS[保单 / 理赔 / 条款工具]
    HAND --> HTOOLS[画像 / 工单草稿工具]
    TOOLS --> RET[retriever<br/>混合检索 + 重排]
    CTOOLS --> RET
    RET --> MIL[Milvus 向量库]
    RET --> PG1[(PostgreSQL<br/>父块)]
    API --> DB[(PostgreSQL<br/>业务表 + checkpointer)]
    API --> AGENT[客服与理赔工作台<br/>X-Agent-Key]
    AGENT -->|GET / PATCH 工单| TICKETS
    AGENT -->|GET / PATCH 理赔| CLAIMS
```

`orchestrator.py` 创建共享的 `StateGraph`，依次注册路由和四个业务工作流，设置入口并注入检查点存储。各工作流在 `workflows/` 中定义节点和连线。新消息从 `route` 进入，确认操作从已暂停的 `confirm_*` 节点恢复。

```text
START → route ─┬→ END（寒暄直接回复）
               ├→ purchase_guidance → END（明确请求代办交易）
               ├→ chitchat → END
               ├→ recommendation_plan ─┬→ validate_plan → confirm_plan → END
               │                       ├→ retry_recommendation → recommendation_plan
               │                       └→ END（无草稿且无需重试）
               ├→ claim ───────────────┬→ validate_claim → confirm_claim → END
               │                       └→ END（咨询、查询或无草稿）
               ├→ human_handoff ───────┬→ validate_handoff → confirm_handoff → END
               │                       └→ END（未收集齐信息）
               └→ fallback → END
```

三个 `validate_*` 节点通过 `Command` 选择进入确认、退回本业务重新收集信息或结束本轮。校验失败时不会展示确认卡。各业务独立设置重试上限，`route` 在新一轮开始时调用相应的 `clear_*_state()` 清理草稿和计数，保留聊天记录及引用。

## 目录结构

```
hm-insurance/
├── agentService/                 # 后端
│   ├── app/
│   │   ├── agents/               # LangGraph 编排核心
│   │   │   ├── orchestrator.py   # 组装父图，设置入口和检查点
│   │   │   ├── workflows/        # 向父图注册各业务的节点和连线
│   │   │   │   ├── routing.py     # 全局分发、交易请求识别、兜底回复
│   │   │   │   ├── chitchat.py    # 注册闲聊子图
│   │   │   │   ├── plan.py        # 方案核验、确认、重试和保存
│   │   │   │   ├── plan_guardrails.py # 识别缺失的草稿，纠正误导性话术
│   │   │   │   ├── claim.py       # 理赔校验、确认和提交
│   │   │   │   ├── handoff.py     # 人工工单校验、确认和提交
│   │   │   │   └── common.py      # 内部提示、会话和草稿标识处理
│   │   │   ├── intent_router.py  # 两级意图识别
│   │   │   ├── insurance_advisor.py # 推荐子图 + 系统提示词
│   │   │   ├── chitchat.py       # 闲聊子图（连续计数 + 阈值引导）
│   │   │   ├── claim_agent.py    # 智能理赔子图（查保单/进度、条款问答、报案草稿）
│   │   │   ├── human_handoff.py  # 转人工子图（信息收集 + 工单草稿）
│   │   │   ├── tools.py          # 十三个业务工具（推荐九个含名称解析与试算 + 工单草稿 + 理赔三个）
│   │   │   ├── middleware.py     # 首轮自动注入用户画像
│   │   │   └── schemas.py        # State / RouteResult / 引用 reducer
│   │   ├── rag/                  # 检索侧：pipeline / retriever / vector_store
│   │   ├── modules/              # auth / chat / chat_thread / claim / human_ticket / insurance_plan / order / policy / pricing / product / audit
│   │   ├── usecases/             # 跨领域用例编排与服务工厂（下单核保、资产汇总、推荐）
│   │   ├── infra/                # 数据库连接池、checkpointer、会话锁
│   │   ├── core/                 # 配置、日志、模型通道工厂、异常
│   │   └── main.py               # 应用入口与生命周期
│   ├── alembic/                  # Alembic 数据库版本迁移环境与脚本（0001_v25_baseline -> 0002_v26_rules_rbac_audit）
│   ├── scripts/                  # 维护脚本（ingest_rag.py 条款入库 / eval_rag.py 检索评测 / eval_e2e.py 多轮评测 / export_demo_seed.py 演示数据导出）
│   ├── data/                     # 数据目录（kb 原条款 / rate_tables 费率表 / optimized 优化后条款，容器运行时卷挂载）
│   ├── tests/                    # unittest 离线回归与隔离 PostgreSQL 集成测试
│   ├── Dockerfile                # 后端服务容器镜像
│   └── requirements.txt          # 后端运行依赖清单
├── frontend/                     # React 前端
│   ├── src/AuthModal.tsx         # 登录与注册弹窗
│   ├── src/AdvisorPage.tsx       # 主对话页（消息、确认卡片、引用面板、方案与工单抽屉）
│   ├── src/advisorState.ts       # 会话隔离、草稿决策、方案状态与错误回滚纯函数
│   ├── src/ProfilePage.tsx       # 个人中心页（保单 / 订单 / 方案 / 理赔 / 人工工单）
│   ├── src/profileState.ts       # 个人中心页签解析、状态映射、格式化与理赔表单校验
│   ├── src/ApplicationPage.tsx   # 投保流程页（动态试算、告知、填单、核保与模拟支付）
│   ├── src/PricingCalculator.tsx # 动态保费试算表单组件
│   ├── src/pricingState.ts       # 动态试算参数预填、校验与模式标签纯函数
│   ├── src/applicationState.ts   # 客户告知、健康告知与投保人/被保人/受益人校验纯函数
│   ├── src/AgentTicketPage.tsx   # 独立客服与理赔工作台页（密钥访问，Tab 切换）
│   ├── src/agentTicketState.ts   # 工单状态与筛选纯函数
│   ├── src/agentClaimState.ts    # 理赔审核状态流转与表单校验纯函数
│   ├── tests/                    # Node 测试与真实 React 组件异步回归
│   ├── Dockerfile                # 前端生产镜像（Vite 构建 + Nginx 反代）
│   └── eslint.config.js          # ESLint 扁平配置
├── deploy/
│   ├── postgres/init/*.sql       # 业务库、RAG 表及预置演示账号数据初始化（01/02/03）
│   └── postgres/migrations/      # 已初始化库的 V15 至 V28 幂等增量迁移
├── docs/
│   ├── evaluation/               # RAG 检索基准、分组多轮端到端基准、离线回归报告与 results/ 逐题原始记录
│   └── images/                   # 本文档中的演示截图
├── .github/workflows/ci.yml       # 后端回归 + 前端 lint / 测试 / 构建持续集成
├── docker-compose.yml            # 全栈一键编排（PG + Milvus + RAG 初始化 + 前后端）
├── .env.example                  # 一键运行环境变量模板
└── README.md
```

## 快速开始

### 方式一：Docker Compose 一键运行

只需本机已安装 Docker（含 Compose v2），即可自动拉起 PostgreSQL 16、Milvus 3.0、首次知识库导入（`--if-empty`，Compose 默认开启 `RAG_PREFER_OPTIMIZED`，复用仓库自带 `data/optimized/` 免 `MINERU_TOKEN`）、FastAPI 后端与 Nginx 前端：

```bash
# 1. 复制模板。使用百炼对话或条款检索时填入 DASHSCOPE_API_KEY
cp .env.example .env

# 2. 一键构建并启动全栈服务
docker compose up -d --build
```

项目保留了 Windows + Docker Desktop（Compose v2）的既有启动验证记录，详见下方「复现验证记录」。当前版本的工作台密钥默认留空；需要使用客服与理赔工作台时，在后端 `.env` 配置 `AGENT_TICKET_KEY`，然后在页面手工输入。

启动完成后：
- 商城与 AI 顾问：<http://localhost:5173>（默认 5173 端口避免与本机 80 端口冲突；如需 80 端口，可在 `.env` 修改 `FRONTEND_PORT=80`）
  - **开箱即用演示账号**：点击登录已自动填入 `test` / `test123`（由 [`03-seed-demo-data.sql`](deploy/postgres/init/03-seed-demo-data.sql) 自动导入完整对话记录、保险方案、有效保单、已审核理赔及人工工单），直接点「登录」即可体验，也可切到「新用户注册」自建账号。
- 独立客服与理赔工作台：首页右上角/页脚可直接点击「客服工作台」，或直接访问 <http://localhost:5173/agent/tickets> / <http://localhost:5173/agent/claims>。手工输入后端配置的密钥后进入；后端留空时接口返回 503。密钥只保留在当前标签页，不配置到任何前端 `VITE_*` 变量。
- 可选启用 Milvus 可视化工具 Attu：`docker compose --profile tools up -d`（访问 <http://localhost:3000>）
- 查看知识库首次导入日志：`docker compose logs -f rag-init`

> 配置模型密钥后，`rag-init` 首次启动会对条款切块并调用百炼 Embedding 写入 Milvus，实际耗时以 `docker compose logs -f rag-init` 为准。后续重启先核对输入摘要、父块和向量，完整产品在解析或模型优化前跳过；静态条款数据与本地预设目录通过卷挂载 `./agentService/data:/app/data:ro` 提供（不再打入后端镜像），生成的优化缓存保存在 `rag_optimized_data` 命名卷。已有数据库请先按[迁移说明](deploy/postgres/migrations/README.md)升级至 V28（含规则、角色、审计、条款回切清单与令牌版本）。旧清单没有输入摘要，升级后首次运行会重新向量化所选产品，可能产生 Embedding 费用。若使用百炼 MaaS 专属推理接入点，请在 `.env` 中显式设置 `DASHSCOPE_BASE_URL`。

#### 复现验证记录

以下为较早版本的验证记录（当时对应早期 V25 阶段）：Windows + Docker Desktop（Compose v2），`cp .env.example .env` 后填入 `DASHSCOPE_API_KEY`，单次执行 `docker compose up -d --build` 完成。现行版本已新增 V28 迁移、Alembic 演进与 `data/` 卷挂载解耦，工作台支持密钥与角色鉴权手工输入；该历史记录不代表本次修改重新完成了全栈容器联调。

| 服务 | 镜像 | 状态 | 端口 |
| --- | --- | --- | --- |
| frontend | anxinbao-insurance-agent-frontend | Up | 5173 |
| backend | hm-insurance-backend:local | healthy | 8001 |
| postgres | postgres:16 | healthy | 5432 |
| etcd | quay.io/coreos/etcd:v3.5.13 | healthy | 2379/2380 |
| minio | milvusdb/minio:RELEASE.2025-04-08T15-41-24Z | healthy | 9000 |
| milvus | milvusdb/milvus:v3.0.0 | healthy | 19530 |
| rag-init | hm-insurance-backend:local | Exited (0) | - |

关键验证项：

- `rag-init` 输出 `RAG知识库构建完成 product_count=48`，48 款产品全部入库并退出 0；`data/optimized/` 的零 `MINERU_TOKEN` 导入与 `greenlet` 依赖生效。
- 前端 <http://localhost:5173> HTTP 200；`test` / `test123` 登录接口返回有效 token，`03-seed-demo-data.sql` 预置数据与 checkpointer 建表生效。
- 当时的演示配置可访问客服工作台；当前配置模板默认禁用工作台，启用后需手工输入自定义密钥。
- minio 的 `mc ready local` healthcheck 通过，`milvusdb/minio` 镜像拉取正常；前端默认端口 5173 避开 80 端口冲突。

本次验证覆盖基础设施、知识库导入、认证与预置演示数据；实时模型对话链路与 Milvus 服务端重排未在该次记录中取证，端到端真实模型评测仍以「已知限制」口径为准。

---

### 方式二：本地开发手动启动

#### 前置条件

- Python 3.11+（建议 3.12）与 pip
- Node.js 18+ 与 npm
- 已就绪的 PostgreSQL 16（首次启动需执行 `deploy/postgres/init/*.sql` 建表）
- 已就绪的 Milvus 3.0（客户端依赖 `pymilvus==3.0.3`），并通过 SSH 隧道映射到本机 `127.0.0.1:19530`
- 一个 DashScope（阿里百炼）API Key；如需首次解析新的条款 PDF，另需准备 MinerU Token（仅运行 API、导入 `.md` 条款或复用已优化 Markdown 时无需配置）

### 1. 准备基础设施

项目依赖独立运行的共享 PostgreSQL 与 Milvus 服务，不强制依赖本机 Docker：

- **PostgreSQL**：在服务端创建数据库后，依次执行 `deploy/postgres/init/01-init-biz-schema.sql`、`02-init-agent-schema.sql`（及可选的 `03-seed-demo-data.sql` 导入 `test` 演示数据）建表。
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
| 应用 | `APP_NAME` | 应用名称 | `安心保` |
| 应用 | `APP_HOST` / `APP_PORT` | 监听地址与端口 | `127.0.0.1` / `8001` |
| 应用 | `APP_DEBUG` | 调试模式 | `true` |
| 日志 | `LOGGING_LEVEL` | DEBUG / INFO / WARNING / ERROR | `INFO` |
| 认证 | `JWT_SECRET_KEY` | JWT 签名密钥（`APP_DEBUG=false` 必填，调试模式留空按进程生成临时密钥） | 空 |
| 认证 | `JWT_ALGORITHM` / `JWT_EXPIRE_MINUTES` | JWT 签名算法 / 令牌有效分钟数 | `HS256` / `10080` |
| 客服 | `AGENT_TICKET_KEY` | 客服工作台独立访问密钥，前端通过 `X-Agent-Key` 请求头传递；**留空则 `/api/v1/agent/*` 接口一律返回 503**，真实值只写本地 `.env` | 空 |
| 数据库 | `DB_HOST` / `DB_PORT` | PostgreSQL 地址 | `localhost` / `5432` |
| 数据库 | `DB_NAME` / `DB_USER` / `DB_PASSWORD` | 库名与凭据 | `insurance` / `insurance` / `insurance123` |
| 模型 | `CHAT_PROVIDER` | 生成类模型全局通道开关：`ollama` / `dashscope` | `dashscope` |
| 模型 | `ROUTE_PROVIDER` / `ADVISOR_PROVIDER` / `CHITCHAT_PROVIDER` / `CLAIM_PROVIDER` / `HANDOFF_PROVIDER` / `CLAUSE_PROVIDER` | 意图识别 / 保险顾问 / 闲聊 / 智能理赔 / 转人工受理 / 条款整理各自的通道；**留空跟随 `CHAT_PROVIDER`**，填 `ollama` 或 `dashscope` 则本节点单独指定 | 空 |
| 模型 | `OLLAMA_MODEL` / `OLLAMA_BASE_URL` / `OLLAMA_REASONING` | Ollama 通道参数 | `qwen3.8` / `http://127.0.0.1:11434` / `false` |
| 模型 | `DASHSCOPE_CHAT_MODEL` | 百炼通道的聊天模型名 | `deepseek-v4.1-flash` |
| 模型 | `DASHSCOPE_API_KEY` / `DASHSCOPE_BASE_URL` | 百炼凭据（核心业务可留空，Embedding 和百炼对话需要密钥） | — / `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 模型 | `MAX_CHITCHAT_COUNT` | 连续闲聊轮次上限 | `5` |
| RAG | `MINERU_TOKEN` | MinerU 解析 Token（**按需必填**，仅首次解析未跳过优化的 PDF 时需要；启动 API、导入 `.md` 或复用优化文件时可留空） | 空 |
| RAG | `EMBEDDING_MODEL` | Embedding 模型名 | `qwen3.7-text-embedding-flash` |
| RAG | `RERANKER_MODEL` | 语义重排模型名 | `qwen3.7-text-rerank` |
| RAG | `MILVUS_HOST` / `MILVUS_PORT` | 向量库地址 | `127.0.0.1` / `19530` |
| RAG | `RAG_OPTIMIZED_DIR` | 优化后 Markdown 存放目录 | `data/optimized` |
| RAG | `RAG_OPTIMIZATION_MAX_TOKENS` | 整篇条款优化的输出预算 | `65536` |
| RAG | `RAG_PREFER_OPTIMIZED` | 导入 `.pdf` 时是否优先复用 `data/optimized/` 中已优化的 Markdown | `false` |

> **安全提示**：`.env` 含真实密钥，已被 `.gitignore` 忽略，请勿提交到仓库。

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

```bash
python -m app.main
# 或：uvicorn app.main:app --host 127.0.0.1 --port 8001
```

健康检查：<http://127.0.0.1:8001/health> 应返回 `{"status":"ok"}`。

### 4. 导入条款知识库（可选但推荐）

将条款文件放入 `agentService/data/kb/`：`.pdf` 走 MinerU 解析 + LLM 整篇优化，`.md` 直接作为结构化正文导入。产品的 `clause_name` 需与该目录下的文件名一致，然后执行：

```bash
cd agentService
python scripts/ingest_rag.py                     # 导入全部 active 产品
python scripts/ingest_rag.py --prefer-optimized  # 优先复用已优化 Markdown 缓存，跳过 PDF 解析与模型优化
python scripts/ingest_rag.py --product-ids 13-24  # 首批 12 款演示产品
python scripts/ingest_rag.py --product-ids 25-48  # 第二批 24 款演示产品
```

脚本会按产品状态 `active` 逐个处理条款、切分父子块，并写入 PostgreSQL 与 Milvus。导入时将最终优化版 Markdown 和 PDF 对应的 `.meta.json` 校验信息保存到 `agentService/data/optimized/`（不再落盘中间解析文件）；仓库已在该目录随附预优化文件，首次复现可直接运行 `python scripts/ingest_rag.py --prefer-optimized`（或设置 `RAG_PREFER_OPTIMIZED=true`），无需配置 `MINERU_TOKEN` 即可跳过 PDF 解析与整篇优化直接入库（文件缺失或校验不通过时需配置 `MINERU_TOKEN` 重新解析）；`--product-ids` 支持逗号列表与闭区间，可用于只导入新增产品，避免把已有 PDF 条款重新送进整篇优化模型。指定的 ID 不存在或非 `active` 时会直接报错，不会静默跳过。详细的数据一致性与失败恢复策略见 [`agentService/scripts/README.md`](agentService/scripts/README.md)。

> 未导入知识库时 API 仍可启动，条款问答提示暂不可用；首次导入后无需重启 API。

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

点击页面「登录」或「让顾问帮我选」后会弹出账号登录/注册弹窗：默认已自动填入演示账号 `test` / `test123`（可通过前端 `VITE_DEMO_ACCOUNT` / `VITE_DEMO_PASSWORD` 覆盖），直接点击登录即可查看预置对话、方案、保单、理赔与人工工单；也可切换「新用户注册」创建个人账号。登录框可选择「自动识别 / 用户名 / 邮箱」，注册时用户名与邮箱在两种命名空间内交叉查重，历史数据导致自动登录命中多个账号时服务端返回 409，切换登录方式后重试即可。前端会将 `accessToken` 与用户信息保存在 `localStorage`，并在页面加载时校验 `/api/v1/auth/me`。首页顶部和页脚提供「客服工作台」直达入口，进入后由工作人员手工输入服务端配置的 `AGENT_TICKET_KEY`，验证成功后仅保存在当前标签页的 `sessionStorage`。后台密钥只配置在服务端，不得写入前端构建环境变量。

> 注：`deploy/postgres/init/01-init-biz-schema.sql` 中预置的 `demo` 种子行仅含占位密码哈希，无法通过真实登录校验；预置体验请直接登录自动填好的 `test` 账号或注册新账号。

## API 概览

所有接口均以 `/api/v1` 为前缀；除健康检查、登录注册与产品浏览接口外，其余受保护接口均需通过请求头 `Authorization: Bearer <token>` 传递访问令牌。客服工作台接口是例外：不使用 JWT，改为请求头 `X-Agent-Key: <AGENT_TICKET_KEY>`。

| 方法 | 路径 | 认证 | 说明 |
| --- | --- | --- | --- |
| GET | `/health` | 公开 | 健康检查 |
| POST | `/api/v1/auth/register` | 公开 | 注册新账号并返回访问令牌 |
| POST | `/api/v1/auth/login` | 公开 | 用户名或邮箱登录并返回访问令牌；可选 `login_type`（`auto` / `username` / `email`），标识同时命中多个账号时返回 409 `AMBIGUOUS_LOGIN_ACCOUNT` |
| GET | `/api/v1/auth/me` | Bearer | 查询当前登录用户信息 |
| GET | `/api/v1/products` | 公开 | 产品列表（可按 `category` 过滤） |
| GET | `/api/v1/products/candidates` | 公开 | 推荐候选产品，按险种、保费和可选的被保人周岁 `insured_age` 筛选 |
| GET | `/api/v1/products/{product_id}/pricing-schema` | 公开 | 获取产品动态保费试算表单结构与默认值 |
| POST | `/api/v1/quotes` | Bearer | 执行动态保费试算并生成报价单（支持查表/适配器/公式三层策略） |
| GET | `/api/v1/quotes/{quote_id}` | Bearer | 查询当前用户名下试算报价单详情 |
| POST | `/api/v1/chat-threads` | Bearer | 创建会话 |
| GET | `/api/v1/chat-threads` | Bearer | 当前用户会话列表 |
| PATCH | `/api/v1/chat-threads/{thread_id}` | Bearer | 重命名会话 |
| DELETE | `/api/v1/chat-threads/{thread_id}` | Bearer | 删除会话 |
| GET | `/api/v1/chat-threads/{thread_id}/messages` | Bearer | 会话历史（含引用与待确认卡片） |
| GET | `/api/v1/insurance-plans` | Bearer | 查询当前用户全部保险方案列表与明细状态 |
| GET | `/api/v1/insurance-plans/{plan_id}` | Bearer | 查询指定保险方案详情与明细状态 |
| DELETE | `/api/v1/insurance-plans/{plan_id}` | Bearer | 删除指定未投保保险方案（含投保记录时返回 409） |
| GET | `/api/v1/policies` | Bearer | 当前用户保单列表 |
| GET | `/api/v1/policies/{policy_id}` | Bearer | 查询指定保单详情 |
| GET | `/api/v1/orders` | Bearer | 当前用户订单列表 |
| POST | `/api/v1/orders` | Bearer | 校验试算单、告知与核保规则，幂等创建待支付订单并将关联明细设为投保中 |
| GET | `/api/v1/orders/{order_id}` | Bearer | 查询指定订单详情 |
| POST | `/api/v1/orders/{order_id}/pay` | Bearer | 模拟支付确认、签发保单（含脱敏证件与受益人）并联动方案状态 |
| POST | `/api/v1/orders/{order_id}/cancel` | Bearer | 取消本人待支付订单，释放关联明细并重新计算方案状态 |
| GET | `/api/v1/claims` | Bearer | 当前用户理赔记录列表（含审核意见与最近审核时间） |
| GET | `/api/v1/claims/{claim_id}` | Bearer | 查询指定理赔案件详情 |
| POST | `/api/v1/claims` | Bearer | 提交理赔申请，必传 `client_request_id`，已到期保单补报须提供 `incident_at` |
| GET | `/api/v1/agent/claims` | `X-Agent-Key` | 审核端查看全部用户理赔案件（可按 `status` 筛选） |
| PATCH | `/api/v1/agent/claims/{claim_id}` | `X-Agent-Key` | 必传 `expected_updated_at`，推进理赔状态、核定赔付金额与填写审核备注 |
| POST | `/api/v1/human-tickets` | Bearer | 创建（或按 `thread_id` + `draft_id` 幂等获取）人工服务工单 |
| GET | `/api/v1/human-tickets` | Bearer | 当前用户人工服务工单列表 |
| GET | `/api/v1/human-tickets/{ticket_id}` | Bearer | 查询指定人工服务工单详情 |
| GET | `/api/v1/agent/human-tickets` | `X-Agent-Key` | 客服查看全部用户工单（可按 `status` 筛选），返回未脱敏联系方式 |
| PATCH | `/api/v1/agent/human-tickets/{ticket_id}` | `X-Agent-Key` | 必传 `expected_updated_at`，更新工单状态与处理备注，`escalated` 时备注必填 |
| POST | `/api/v1/chat` | Bearer | 发送消息 / 提交确认结果（SSE 流式响应） |

### 分页接口

产品、会话、方案、保单、订单、理赔、人工工单及两个工作台列表均额外提供 `/page` 分页端点（如 `GET /api/v1/orders/page?page=1&page_size=20`），与原全量端点并存。`page` 从 1 起、`page_size` 取 1~100，非法值返回 422；响应统一为 `{ items, page, page_size, total }`，`total` 为过滤后的总条数，由数据库 `COUNT` 查询得出，`items` 用 `LIMIT/OFFSET` 切片。客服端分页端点复用 `X-Agent-Key`，并支持与原端点相同的 `status` 筛选。前端在首页产品区、个人中心、顾问会话列表与客服工作台接入这些端点，翻页与筛选均走服务端；分页控件**始终可见**（不按总数隐藏，单页或空数据时仅显示禁用状态）且置于列表底部居中，切换分类或筛选时重置到第 1 页，当前页越界时回退到最后一页。首页产品区与 3 列网格对齐，每页条数可选 6 / 12 / 18 / 24，默认 6；切换每页条数同样重置到第 1 页。个人中心、顾问会话与工作台每页 20 条。个人中心刷新保留各页签页码，删除末页最后一项后自动回退，提交新理赔后显示最新一页并更新总数。

`/api/v1/chat` 的 SSE 事件类型：`message`（回答文本）、`additional_info`（条款引用来源）、`interrupt`（`plan_confirm` 方案确认卡片 / `claim_confirm` 理赔确认卡片 / `handoff_confirm` 工单确认卡片）、`error`、`done`，另有 `: ping` 心跳。

## 关键实现说明

### 意图路由

`route_node` 优先处理明确要求代为投保、下单、支付或出单的指令，由 `purchase_guidance` 给出固定说明。其余消息结合上一轮工作流与最近一条可展示的 AI 回复，按以下顺序识别。

1. 正则完整匹配"你好 / 谢谢 / 再见"等寒暄 → 直接返回固定文案并跳到 END，不调用模型、不进入闲聊子图、不计入闲聊次数。
2. 其余消息调用 LLM 并通过 `with_structured_output(RouteResult)` 输出 `intent + reason`，再用 `Command(goto=intent)` 分发。

### 方案确认与重做

`save_insurance_plan` 只把方案写成 `pending_plan` 草稿，不写库。父图检测到草稿后先进入 `validate_plan` 核对产品编号、名称、险种与在售状态的一致性并签发 `draft_id`（不一致或下架则在重试上限内直接退回重做，不展示错误卡片），通过后才进入 `confirm_plan` 暂停等待用户决策（提交决策时服务侧校验草稿与当前挂起中断匹配）：

- **approve**：以 `(thread_id, draft_id)` 为主键写入 `insurance_plan_confirmations`。首次确认时复核产品，在同一事务中提交回执、方案和明细。产品无效或已下架时回滚并引导重新推荐。
- **reject**：清空草稿，把原因作为修改诉求跳回推荐子图，重新查询候选产品并生成新草稿；
- **discard**：清空草稿并直接结束本轮，不再重跑推荐或弹出确认卡片；
- 用户拒绝后重新推荐和产品核验失败共用 `retry_after_reject`，最多重试 2 次。普通推荐中，模型声称已生成草稿却漏调工具时，`retry_unissued_plan_count` 允许补试 1 次。两种上限互斥，恢复已排队的重试时也会检查次数。
- 最后一次尝试生成的草稿仍会进入校验。若重做后仍没有草稿，或普通推荐补试后仍提示不存在的确认卡，系统会说明本次未生成草稿、未保存新方案，并清空本轮草稿和计数。普通补试后如需追问预算等信息，用户会看到追问。

正常完成后重复提交会因没有待确认的中断而返回 `409`。如果业务事务已提交、检查点仍停在确认前，再次执行 `approve` 会核对回执归属并返回原方案编号。删除未投保方案后，回执中的 `plan_id` 置空，重放旧确认不会重建方案。调整后重新签发的草稿有新的 `draft_id`，可以独立保存。

若确认卡片展示期间用户未点击按钮而在输入框直接发出新消息，路由节点会主动清空残留草稿，防止后续普通咨询后重复弹出旧方案卡片。中断放在父图独立节点而非工具内部，是因为工具内 `interrupt` 在恢复时会重放整个 ReAct 循环，导致重复查询与重复生成方案。

### 已保存方案管理、个人中心与删除保护

顾问通过 `update_insurance_plan` 或 `delete_insurance_plan` 准备变更，在 `plan_confirm` 卡片展示新旧方案或实际待删清单。卡片的 `change.operation` 为 `update` 或 `delete`。前端提交 `action`（`approve` 或 `discard`）、`draft_id` 和 `operation`，目标与新内容取自服务端检查点。

确认后按固定顺序锁定本次清单，复核归属、版本、投保状态和待支付订单。任一目标变化都会取消整批操作。修改保留主方案编号，在同一事务内更新内容、替换未投保明细并写入回执。取消或写入失败时保留原方案。批量删除不影响确认卡生成后新增的方案。

顾问页「我的方案」和个人中心均展示方案与明细状态。未投保明细可点击「去投保」进入 `/apply` 进行保费试算与核保。投保中的明细可点击「继续投保」打开原订单。只有处于投保中的明细有唯一一笔待支付订单，且订单中的方案、明细及产品相符时，才会返回 `pending_order_id`。若有多笔待支付订单，请先在「我的订单」取消多余订单。

| 操作 | 订单 | 对应方案明细 | 主方案 |
| --- | --- | --- | --- |
| 核保通过并下单 | `pending_payment` | `applying` | `applying` |
| 取消待支付订单 | `cancelled` | 无其他待支付订单时恢复 `uninsured`，保留已投保明细 | 全部明细未投保时恢复 `uninsured` |
| 模拟支付成功 | `completed` | `insured` | 全部明细已投保为 `insured`，否则为 `applying` |

试算页从已核对的报价恢复输入。修改年龄、保额、免赔额等参数会取消正在进行的试算并清空旧报价。只有产品、试算模板版本和参数都匹配的报价才能用于下一步。整数和金额按数值比较，免赔额 0 与未填写分开处理，普通选项仍按原值和类型比较。

试算、建单和待支付订单出单时均核对产品限制。系统按条款文件名读取[产品规则](agentService/app/modules/pricing/terms.py)，结合在售产品的适用人群和试算模板，限制主险保额、职业、免赔额和缴费期限。14 号产品要求父母或法定监护人投保，20 号的缴费期间与保障期间一致，23、25、35 号免健康告知。旧单如不再满足承保条件，须取消后重新试算。已签发保单与已完成订单保留原记录。

2、6、10 号的标准计划统一使用 `standard`。相同保额下，只有费率行覆盖全部已选条件时才查表。未配置对应计划的模拟报价会退回演示公式。演示仅覆盖当前页面提供的年缴档位和单被保人流程，未实现团体投保、单次行程、趸缴或全量条款解析。更换条款文件时需同步核对产品规则和试算模板。

顾问得知被保人周岁后，通过 `insured_age` 查询候选。未传预算时，查询先核对产品及在用试算模板的年龄交集，再按目录起价排序。传入 `premium_min` 时将它作为单款年缴预算上限（含），按照已知年龄、性别和社保情况及其余默认档位执行只读试算，按试算结果筛选、排序后每个险种默认取前 5 款。候选返回 `estimated_premium`、`estimate_answers` 和 `pricing_mode`，不写入报价单。指定其他档位时需重新试算。草稿确认前和保存时都会再次检查画像里可明确识别的被保人周岁。缺失年龄时保留原有查询方式，月龄、天数和年龄段不直接按周岁处理。

演示公式以各产品自己的基础档位为起点。固定保额对应的保额系数为 1，各项相对系数之积为 R，基础保费为 B，初始加费 E = B × (R − 1)。若目录有上限，设参考区间宽度为 W，正加费折算为 W × E / (W + E)。最终金额按分四舍五入。此公式只用于演示估算，费率表、适配器报价和历史订单保持原值。

需健康告知的产品默认未作答，用户必须明确选择。异常情况转人工复议。本人投保时姓名、证件号须一致，为他人投保时证件号须不同。14 号产品要求监护人年满 18 周岁，无法从证件确认年龄时转人工核实。旧待支付订单若缺少所需的明确告知或监护人年龄，须取消后重新投保。已签发保单保持不变。

核保按北京时间的自然日计算周岁。试算年龄必须与证件或出生日期计算出的周岁完全一致。试算和新建订单均按产品与模板的年龄交集校验，核保还会检查出生满多少天或月的限制。按性别定价的产品要求被保人性别与试算条件一致：18 位居民身份证由证件号自动识别性别，其他证件须在填单页明确选择；订单快照记录性别与核验来源，支付出单前再次核对，旧待支付订单缺少该核验记录的须取消后重新投保。

保障期限随报价、订单明细和保单保存。终身保障没有固定到期日，定期和保至指定年龄的保障按保单周年计算，2 月 29 日的周年日在平年取 2 月末。缴费年限和保证续保年限另行处理。演示产品 47 的条款未指定固定年数，默认模板提供 20 年、30 年两种演示选项。缺少可核对期限的寿险不能直接出单。

支付前还会核对投保人、被保人、受益人、客户告知、原报价参数及订单明细。资料缺失或互相矛盾时返回 422，订单保持待支付，可取消后重新投保。旧版默认医疗险、意外险及产品 6、10 的已知一年期模板可补齐未记录的保障期限。已签发保单不随规则升级自动改写；旧规则下允许试算年龄与实际周岁相差 1 岁的待支付订单在升级后无法直接支付，需取消后按当前年龄重新试算并下单。

直投和方案投保共用报价。每个用户的同一份单产品报价最多关联一笔未取消订单，已出单也占用该报价。相同请求编号和投保资料重试返回原订单。未提供请求编号时按报价编号重试。换请求编号重复使用已占用的报价、或复用请求编号但改变投保资料，均返回 `409 ORDER_CONFLICT`。取消后可用有效报价重投。历史重复订单须先核对并取消多余待支付单，详见[数据库升级说明](deploy/postgres/migrations/README.md)。

保单列表与详情优先展示签发时的试算资料，包括核保核对过的周岁。方案原画像单独保留，旧保单仅有画像时标注为历史参考。读取历史保单不会改写数据库。

每次操作在同一事务中更新订单与关联方案。同一明细重复提交相同请求返回原订单，已有待支付订单时另行下单返回 `409`。唯一的线上模拟出单入口为 `POST /api/v1/orders/{order_id}/pay`，重复支付返回同一保单。新建订单时检查试算单有效期。已受理的同一请求在报价过期后重试仍返回原订单。取消订单后再下单会重新校验报价。续付时仍要核对原始报价的用户、产品和金额。旧的直接标记投保接口已移除。查询订单或保单时不会创建任何交易记录。

历史订单的明细和推荐快照中至少要有一份完整的方案关联，且编号不能互相矛盾。发现异常时，系统拦截支付并保护能识别的关联方案。用户仍可在「我的订单」取消订单。只有能够唯一核实用户、方案明细和产品时才会释放明细。若取消后方案仍显示投保中，请联系人工客服核对。

为避免误删已产生投保事实的记录，前端抽屉、个人中心、HTTP 接口与 AI 工具 `delete_insurance_plan` 执行统一保护规则：

- 仅当主方案及全部明细均为 `uninsured`（未投保）且没有关联的待支付订单时才允许删除。
- 当方案处于 `applying`（投保中）或 `insured`（已投保）时：前端禁用删除按钮并给出提示，`DELETE /api/v1/insurance-plans/{plan_id}` 返回 `409 Conflict`（`INSURANCE_PLAN_NOT_DELETABLE`），AI 工具单删返回受保护拦截信息，AI 批量删除（`all_plans=true`）则只删除未投保方案并报告受保护跳过的数量。

### 智能理赔闭环与后台审核

个人中心直接报案时，前端每次新建表单生成一个 `client_request_id`（UUID）。重试相同请求返回已有案件，复用编号更改内容返回 `409 CLAIM_REQUEST_CONFLICT`。对话报案仍按会话及草稿编号去重。

保单列表和详情按查询时刻计算实际保障状态。保障自 `effective_at` 起生效，到 `expires_at` 时截止，终身保单无固定截止时间。查询不会更新数据库。个人中心、对话草稿和最终提交均校验保障期。保障中的保单可沿用旧接口省略出险时间，已到期保单补报必须填写保障期内的 `incident_at`，不接受未来时间、未生效或已终止的保单。页面按北京时间录入，接口接收带时区的 ISO 8601 时间。审核端分别展示出险和报案时间。

意图路由将报案、理赔责任、理赔材料、理赔流程与进度查询分发至 `claim` 子图，并在多轮追问保单选择或出险说明期间保持该工作流。子图可调用 `list_my_policies`、`list_my_claims`、`query_product_clause`（与咨询顾问共享 `ClauseRefCounter` 与 `[ref-xxx]` 引用溯源通道）及 `save_claim_draft`。当用户明确要发起报案并提供关联保单与出险信息后，父图 `validate_claim` 核验保单归属与保障状态并签发 `draft_id`，`confirm_claim` 通过 `interrupt` 展示可编辑理赔确认卡片：

- **approve**：将卡片内编辑的保单、出险时间、金额与出险说明按白名单合并校验，按 `(thread_id, draft_id)` 幂等写入 `claims` 表（`status="submitted"`）；字段或保障时间校验失败时在重试上限内退回理赔子图引导修正；
- **discard**：清空草稿直接结束本轮。

独立工作台（`/agent/tickets` 与 `/agent/claims`）通过 `X-Agent-Key` 接入 `GET / PATCH /api/v1/agent/claims`，支持按状态筛选与抽屉审核：状态遵循 `submitted → reviewing → approved / rejected → paid` 约束（`rejected` 可打回 `reviewing` 重审，`paid` 为终态不可回退），驳回必填 `review_note`，通过时须明确填写 `approved_amount`，赔付沿用核定金额。退回重审后须重新核定。V20 升级会单独保留来源无法确认的历史金额，已运行早期 V20 的库需结合升级前备份核对。个人中心和工作台分别展示原申请金额 `requested_amount` 和核定金额 `approved_amount`，历史案件无法还原原申请金额时显示“未记录”。

新报案可填写 `requested_amount`，对话草稿仍使用 `amount` 表示申请金额。审核接口兼容旧版 `amount` 作为核定金额输入。列表和详情保留旧版 `amount` 展示字段，已通过和已赔付案件显示核定金额，其他状态显示申请金额。

工作台提交审核时，将打开案件时的 `updated_at` 原样传入 `expected_updated_at`。后端按案件编号、原状态和更新时间执行条件更新。并发写入或表单版本过期时返回 `409 CLAIM_REVIEW_CONFLICT`，工作台刷新列表，已提交的金额和备注保持不变。客服工单同样要求版本，锁定记录并比对后更新，版本过期返回 `409 TICKET_UPDATE_CONFLICT`。两个接口缺少版本均返回 422。

### 转人工工单确认

意图路由把投诉、纠纷、核保人工复议、理赔争议与明确的「转人工」请求分到 `human_handoff` 子图，并在多轮追问期间保持该工作流，避免简短的姓名或电话被误判成普通咨询。子图结合历史对话归纳咨询分类与问题描述，只在姓名、有效联系电话、问题描述齐全时调用 `save_handoff_draft` 写入 `pending_handoff`。父图 `validate_handoff` 用 `HandoffTicketCreate` 校验并签发 `draft_id`，`confirm_handoff` 以 `interrupt` 暂停展示可编辑确认卡：

- **approve**：把卡片内编辑的字段与草稿按白名单合并后再次校验，按 `thread_id + draft_id` 幂等写入 `human_handoff_tickets`，返回脱敏后的手机号与保单号；合并后校验不通过则在重试上限内退回受理子图重新收集；
- **discard**：清空草稿直接结束本轮。

提交决策时服务侧先校验挂起中断的类型与草稿 ID，再校验工单载荷，过期卡片、跨会话提交与非法字段都在写库前被拦截。确认卡片刷新后由历史接口按 `interrupt_type=handoff_confirm` 恢复；已建工单可在页面上方「人工工单」抽屉查看。

### 附加信息与引用的双通道

custom 事件流过即走、不进 State，因此条款引用（`ref-xxx`）走两条路：

- **实时通道**：条款检索工具内安全调用 `get_stream_writer()` → `astream(stream_mode=["messages","custom"], subgraphs=True)` 捕获 → 转 SSE `additional_info` → 前端同步渲染可点击角标；
- **持久通道**：流中累积到局部变量 → 流结束后仅按**本轮新产生**的最终 `AIMessage.id` 写入 `State.additional_info`（避免未产出新回复的 `interrupt` 误覆上一轮消息）→ checkpointer 落库 → 刷新后由历史接口按消息 id 恢复。

前端通过正则扫描 `[ref-xxx]` 标记，与来源字典匹配才渲染为角标，未匹配则原样显示文本。

### 产品名称解析

`query_product_clause` 要求 `product_id`，而用户常用简称提问（如「福满佳C款悦享版」「尊享e生2026」）。顾问子图的 `resolve_product_by_name` 一次读取在售产品，对 `name` / `clause_name` / `insurer` 做 NFKC 归一化后先精确子串匹配，简称跳过中间词时用有序子序列兜底，只返回 `product_id`、名称、条款名、险种等轻量字段。命中唯一精确结果后模型再调用 `query_product_clause`；多候选或非精确命中先向用户确认。相同基准集与判据下，该工具使 3 条未定位产品的条款问答全部给出带角标的正确结论，代价是每次名称解析多一次数据库查询。

### 并发与一致性

前端收到完整 `done` 事件后才认定本轮已完成。流提前结束会重新读取会话，不自动重发确认请求。遇到 `CHAT_THREAD_BUSY` 保留确认卡及编辑内容，遇到 `STALE_INTERRUPT_DRAFT` 或 `NO_PENDING_INTERRUPT` 重新同步服务端状态。人工核保复议只在页面内存中传递预填内容，刷新后清空，用户主动发送后才进入聊天记录。


- 每个聊天请求持有一个PostgreSQL session 级 advisory lock，跨 worker 互斥同一会话的并发写入；
- 锁使用独立连接，长 SSE 请求不占用业务连接池；请求取消时通过 `CancelScope(shield=True)` 保证锁会话正常关闭；
- 删除会话在 checkpointer 事务内 `SELECT … FOR UPDATE` + `adelete_thread` + 删除业务行，保证原子性。

登录、注册与聊天接口的滑动窗口限流使用应用进程内的状态（`app.state`），当前部署为单 worker（`--workers 1`）。扩容到多 worker 时每个进程各自计数，实际限流阈值会变成配置值乘以 worker 数；扩实例前需将限流状态外置到共享存储，并配置 `RATE_LIMIT_TRUSTED_PROXIES` 使反向代理后的客户端 IP 识别正确。

## 量化评测

项目在 [`docs/evaluation/`](docs/evaluation/README.md) 中归档了 2026-12-02 的检索评估基准：

- **RAG 检索评测（30 题，10 份真实 PDF）**（[`rag-30-4modes-report.md`](docs/evaluation/rag-30-4modes-report.md)、[`rag-reviewed-30.jsonl`](docs/evaluation/rag-reviewed-30.jsonl)）：
  - `dense`：`hit_rate@1 = 0.4667`、`mrr@1 = 0.4667`，p50 延迟 `105.13 ms`
  - `bm25`：`hit_rate@1 = 0.7333`、`mrr@1 = 0.7333`，p50 延迟 `60.69 ms`
  - `hybrid`：`hit_rate@1 = 0.6333`、`hit_rate@3 = 0.9667`，p50 延迟 `69.04 ms`
  - `hybrid_rerank`（稠密 + BM25 + 语义重排）：`hit_rate@1 = 1.0000`、`mrr@1 = 1.0000`，p50 / p95 延迟 `493.71 / 882.74 ms`
  - **题库边界**：30 题均在已知 `product_id` 下从单个 PDF 指定章节抽题，复核为程序机检定位 + AI 辅助语义复核（`not a human gold standard`）；`1.0000` 仅说明封闭单章节基准上重排/检索有效，不能直接外推为开放域跨产品泛化能力。

上述检索评测由 [`agentService/scripts/eval_rag.py`](agentService/scripts/eval_rag.py) 复现，逐题原始记录与运行元数据归档在 [`docs/evaluation/results/`](docs/evaluation/results/)：

```bash
cd agentService
python scripts/eval_rag.py --offline   # 从 120 条归档记录重算，与归档报告逐项比对（当前误差 0）
python scripts/eval_rag.py --live      # 在当前知识库重跑四模式，按时间戳落盘新结果
```

`--offline` 不需要 API Key 或外部服务；`--live` 需要 `DASHSCOPE_API_KEY`、Milvus 与 PostgreSQL。2026-12-12 在当前生产配置（DashScope embedding + `insurance_collection`）上的重跑结果为：`dense` hit@1 `0.9667`、`bm25` `0.8667`、`hybrid` `1.0000`、`hybrid_rerank` `1.0000`（120 条记录 0 错误），但 p50 延迟升至 `671.48 / 1074.97 ms`（当前 DashScope Embedding 下 `hybrid` 已饱和达 `1.0`，语义重排在此配置下主要是延迟开销）。归档运行使用 Ollama 4096 维 embedding 与另一 collection，**两次指标不可直接对比**，配置差异与口径边界见 [`docs/evaluation/README.md`](docs/evaluation/README.md)。

**端到端对话评测**覆盖 20 个会话组、30 个基准轮。2026-12-14 使用新版规则离线复核了 12 月 12 日的三次采集，未重新调用模型。查看[评测报告](docs/evaluation/e2e-multiturn-report.md)和[各次结果及评分口径](docs/evaluation/README.md#分组多轮端到端回答评测)。

- 最新归档的 AI 辅助标注将 30 轮全部判为正确。复核后 **29/30** 轮通过。`mt-016` 把保存推荐方案说成了确认投保，实际回执只显示方案已保存。
- 12 道条款题的正文角标全部可追溯到指定产品和条款。这 12 道题来自已有检索题库，只覆盖 4 款产品。引用是否支持结论仍需语义复核。
- 三类业务中，只有保存方案要求实际确认并取得回执。两次方案确认都收到成功回执，其中一次属于额外触发。理赔和转人工的 3 次追问符合当轮要求，未验证建单结果。
- 整轮耗时 P50 / P95 为 10.98 / 16.97 秒，包含模型推理、工具调用与流式传输。历史记录没有单独统计首字耗时。

```bash
cd agentService
python scripts/eval_e2e.py --score                  # 从归档记录重算，无网可跑
python scripts/eval_e2e.py --score --write-report  # 重建 docs/evaluation/e2e-multiturn-report.md
python scripts/eval_e2e.py --collect               # 仅限测试环境，会调用模型并自动确认可办理的草稿
```

## 测试与构建

后端离线回归测试（434 项）：

```bash
cd agentService
.\venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

测试使用标准库 `unittest`，外部数据库、模型与 Milvus 调用由离线替代对象隔离（部分仓储与认证测试基于内存 SQLite）。覆盖范围包括注册登录与 JWT 验签/伪造 `x-user-id` 拦截、聊天前置校验与无中断/过期草稿拦截、SSE 心跳与断流清理、同轮多产品条款与候选产品引用隔离、产品名称归一化与简称解析、会话互斥、画像首轮注入、方案产品一致性校验、方案列表与详情查询及投保状态联动、下单与支付幂等、取消与删除保护、历史保单只读展示、保单/订单/理赔跨用户隔离与有效保单理赔申请校验、仅未投保方案可删除与已投保/投保中方案双通道（HTTP 409 / AI 工具）拦截回滚、智能理赔子图消息清洗与轮次熔断、理赔草稿校验/确认中断/幂等建单与跨用户冲突保护、理赔审核端密钥校验/状态流转矩阵/必填核定金额与驳回说明、转人工子图消息清洗与工具轮次熔断、工单草稿校验与确认/载荷校验退回、中断类型识别与载荷校验、工单幂等与脱敏、问题描述用户视角契约、客服端点密钥校验与未配置禁用、跨用户可见与用户/客服脱敏差异、状态更新前异步刷新 `updated_at` 与备注必填、非法状态与未知工单、动态保费试算三层策略与职业区间包含校验、试算单鉴权与参数校验、核保年龄双源核对与非身份证号出生日期拦截、健康告知异常人工复议、支付与取消状态白名单、脱敏出单与待支付订单取消重投、RAG 并发锁与导入失败补偿、Markdown 条款跳过 PDF 解析与整篇优化、PDF 条款仍执行整篇优化、优先复用已优化 Markdown 缓存开关与回退、MINERU_TOKEN 按需校验、基础配置默认值、条款路径与空内容校验，以及导入脚本 `--product-ids` 的区间/列表解析、缺失 ID 拦截、`--prefer-optimized` 参数透传与 `--if-empty` 逐产品校验与失败续传等。

前端单元测试、代码检查与构建：

```bash
cd frontend
node --experimental-strip-types --test tests/*.test.ts
npm run lint
npm run build
```

前端单元测试涵盖会话隔离、中断识别（方案 / 理赔 / 转人工）、理赔与工单表单规范化及校验、决策载荷构建、方案状态标签映射与删除保护边界、动态试算模式映射、画像预填、报价参数一致性与回退恢复、投保客户/健康告知与投保人/被保人/受益人校验、周岁严格匹配与保障期限展示、分页参数校验与切片及单页/空数据页码收敛、产品展示页每页条数选项、SSE 错误状态码解析、个人中心汇总接口/懒加载与保单/订单/理赔状态映射、React Router 路由守卫与 404 回退、以及客服工单与理赔审核工作台的状态流转、筛选、审计轨迹与提交校验。

持续集成：[`.github/workflows/ci.yml`](.github/workflows/ci.yml) 在 `main` 的 push 与 pull request 上自动执行上述后端离线回归、PostgreSQL 16 服务容器初始化与 V25–V28 与 Alembic 迁移校验，以及前端 lint、`npm test` 与 `npm run build`。CI 不调用 DashScope 或 Milvus，配置层占位值 `ci-placeholder` 仅用于满足启动校验，不发起真实模型调用。并发注册和迁移的本地 PostgreSQL 验证命令见[后端测试说明](agentService/tests/README.md)。

## 已知限制

为保持诚实，以下功能在当前版本中**尚未落地**，不应视为已实现：

- **兜底节点（`fallback`）**：意图无法识别的兜底节点目前仍返回固定引导文案；理赔问答、自助报案与后台审核流转已完整接入。
- **在线人工坐席会话**：转人工是异步工单回电，不即时接入真人客服。子图收集姓名、有效电话、第一人称诉求与咨询分类，确认卡片提交后按 `thread_id + draft_id` 幂等写入工单，客服在工作台按预留联系方式回电并更新 6 种状态与处理备注。当前对话不转接坐席，聊天页不接收坐席消息，没有排队与回执回流；`preferred_time` 只记录方便回电时间，不触发外呼。提示词已写明这一边界，要求如实告知用户「登记信息、等待回电」，不承诺即时接入。
- **真实保司接口、真实支付渠道与全量 PDF 费率解析**：系统已完整打通「动态保费试算（`table` / `mock_adapter` / `demo_formula`）→ 客户告知 → 健康告知（异常转人工核保复议）→ 投保人/被保人/受益人核保校验 → 幂等下单 → 模拟支付确认与电子保单签发」闭环；但支付环节仍为站内模拟确认、未接入微信/支付宝真实收单，保司试算与承保采用 `mock` 规则与公式兜底（`data/rate_tables/` 下的 10 份费率表 PDF 仅产品 2/6/10 录入少量结构化样例，其余产品尚未批量抽取入库）。
- **评测体系**：[`docs/evaluation/`](docs/evaluation/README.md) 已归档 30 题 RAG 检索基准（Hit@k / MRR / 延迟）与逐题原始记录，检索评测可由 [`agentService/scripts/eval_rag.py`](agentService/scripts/eval_rag.py) 离线重算（与归档报告误差 0）或在线重跑四模式（新产物默认落盘至 `output/evaluation/`）；另有 30 轮分组多轮端到端回答基准集、[`agentService/scripts/eval_e2e.py`](agentService/scripts/eval_e2e.py) 采集/重算脚本与三次真实模型对话采集（复核结果、阶段达标率与办理覆盖范围见 [`e2e-multiturn-report.md`](docs/evaluation/e2e-multiturn-report.md)），标注为 AI 辅助初判而非人工金标准，**尚未建立自动化在线评估门禁**。
- **后台密钥与数据库迁移**：客服与理赔工作台支持共享密钥与员工/管理员角色鉴权；共享密钥默认留空禁用，启用后手工输入，不注入前端；旧版本曾将自定义密钥配置到 `VITE_AGENT_TICKET_KEY` 的部署应更换后端密钥并重建前端。已初始化的库在部署新版后端前按顺序补齐 [V15 至 V28 的增量迁移](deploy/postgres/migrations/README.md)，首次初始化由 init SQL 完成。
- **Markdown 渲染**：前端为轻量自实现，不解析 HTML 标签；条款中的 `<sup>` 已在工具层转换为「（注N）」。

## License

本项目仅用于个人学习与作品展示。条款 PDF 与产品数据的版权归各保险公司所有，请勿用于商业用途。
