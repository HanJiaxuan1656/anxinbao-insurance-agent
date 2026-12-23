# 本地部署、环境变量与历史复现记录

> 本文承接自根目录 [README.md](../README.md)，保留完整手动启动步骤、全量环境变量参考与早期 Docker Compose 复现验证记录。数据库存量增量升级请见 [deploy/postgres/migrations/README.md](../deploy/postgres/migrations/README.md)。

## 方式二：本地开发手动启动

### 前置条件

- Python 3.11+（建议 3.12）与 pip
- Node.js 18+ 与 npm
- 已就绪的 PostgreSQL 16（首次启动需执行 `deploy/postgres/init/*.sql` 建表）
- 已就绪的 Milvus 3.0（客户端依赖 `pymilvus==3.0.3`），并通过 SSH 隧道映射到本机 `127.0.0.1:19530`
- 一个 DashScope（阿里百炼）API Key；如需首次解析新的条款 PDF，另需准备 MinerU Token（仅运行 API、导入 `.md` 条款或复用已优化 Markdown 时无需配置）

### 1. 准备基础设施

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

在 `agentService/.env` 中填写以下键值：

| 分组 | 变量 | 说明 | 默认值 |
| --- | --- | --- | --- |
| 应用 | `APP_NAME` | 应用名称 | `安心保` |
| 应用 | `APP_HOST` / `APP_PORT` | 监听地址与端口 | `127.0.0.1` / `8001` |
| 应用 | `APP_DEBUG` | 调试模式（生产默认关闭，本地开发可在 `.env` 显式设为 `true`） | `false` |
| 日志 | `LOGGING_LEVEL` | DEBUG / INFO / WARNING / ERROR | `INFO` |
| 认证 | `JWT_SECRET_KEY` | JWT 签名密钥（`APP_DEBUG=false` 时必填） | 空 |
| 认证 | `JWT_ALGORITHM` / `JWT_EXPIRE_MINUTES` | JWT 签名算法 / 令牌有效分钟数 | `HS256` / `1440` |
| 客服 | `AGENT_TICKET_KEY` | 客服工作台独立访问密钥，**留空则 `/api/v1/agent/*` 返回 503** | 空 |
| 数据库 | `DB_HOST` / `DB_PORT` | PostgreSQL 地址 | `localhost` / `5432` |
| 数据库 | `DB_NAME` / `DB_USER` / `DB_PASSWORD` | 库名与凭据 | `insurance` / `insurance` / `insurance123` |
| 数据库 | `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | 业务 SQLAlchemy 连接池大小与溢出 | `5` / `10` |
| 数据库 | `DB_COORDINATION_POOL_SIZE` | 会话互斥锁池独立上限 | `16` |
| 数据库 | `DB_CHECKPOINT_POOL_MIN_SIZE` / `DB_CHECKPOINT_POOL_MAX_SIZE` | 检查点连接池最小 / 最大连接数 | `1` / `5` |
| 模型 | `CHAT_PROVIDER` | 生成类模型全局通道开关：`ollama` / `dashscope` | `dashscope` |
| 模型 | `ROUTE_PROVIDER` / `ADVISOR_PROVIDER` / `CHITCHAT_PROVIDER` / `CLAIM_PROVIDER` / `HANDOFF_PROVIDER` / `CLAUSE_PROVIDER` | 节点级通道覆盖，留空跟随 `CHAT_PROVIDER` | 空 |
| 模型 | `OLLAMA_MODEL` / `OLLAMA_BASE_URL` / `OLLAMA_REASONING` | Ollama 通道参数 | `qwen3.8` / `http://127.0.0.1:11434` / `false` |
| 模型 | `DASHSCOPE_CHAT_MODEL` | 百炼通道聊天模型名 | `deepseek-v4.1-flash` |
| 模型 | `DASHSCOPE_API_KEY` / `DASHSCOPE_BASE_URL` | 百炼凭据 | — / `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 模型 | `LLM_REQUEST_TIMEOUT_SECONDS` / `LLM_STREAM_CHUNK_TIMEOUT_SECONDS` / `LLM_MAX_RETRIES` | 在线对话请求超时、百炼流式单块超时与最大重试次数 | `60` / `30` / `2` |
| 模型 | `LLM_MAX_HISTORY_TURNS` / `LLM_MAX_HISTORY_CHARS` / `LLM_MAX_ADDITIONAL_INFO_ENTRIES` | 送模前历史裁剪轮次 / 字符上限及引用字典条数上限 | `12` / `24000` / `200` |
| 模型 | `MAX_CHITCHAT_COUNT` | 连续闲聊轮次上限 | `5` |
| RAG | `MINERU_TOKEN` | MinerU 解析 Token（仅首次解析未跳过优化的 PDF 时必填） | 空 |
| RAG | `EMBEDDING_MODEL` / `RERANKER_MODEL` | 向量化 / 重排模型名 | `qwen3.7-text-embedding-flash` / `qwen3.7-text-rerank` |
| RAG | `RAG_ENABLE_RERANK` | 是否启用远程语义重排；设为 `false` 时改用 Milvus 内置 RRF 融合以降低检索延迟 | `true` |
| RAG | `RAG_CLAUSE_FAST_PATH` | 首轮、单产品全名、标准条款问题使用只读短链路；`false` 恢复普通顾问流程。修改后重启后端，Compose 需重新创建服务 | `true` |
| RAG | `MILVUS_HOST` / `MILVUS_PORT` | 向量库地址 | `127.0.0.1` / `19530` |
| RAG | `RAG_OPTIMIZED_DIR` / `RAG_PREFER_OPTIMIZED` | 优化后 Markdown 缓存目录与复用开关 | `data/optimized` / `false` |
| RAG | `RAG_PARSE_TIMEOUT` / `RAG_OPTIMIZATION_MAX_TOKENS` | 条款解析超时秒数与整篇优化输出预算 | `900` / `65536` |

> **安全提示**：`.env` 含真实密钥，已被 `.gitignore` 忽略，请勿提交到仓库。

### 3. 安装依赖并启动后端

```bash
cd agentService
python -m venv venv
# Windows
venv\Scripts\activate
# macOS / Linux
source venv/bin/activate

pip install -r requirements.txt
python -m app.main
# 或：uvicorn app.main:app --host 127.0.0.1 --port 8001
```

### 4. 导入条款知识库（可选但推荐）

将条款文件放入 `agentService/data/kb/`：`.pdf` 走 MinerU 解析 + LLM 整篇优化，`.md` 直接作为结构化正文导入。

```bash
cd agentService
python scripts/ingest_rag.py                     # 导入全部 active 产品
python scripts/ingest_rag.py --prefer-optimized  # 优先复用已优化 Markdown 缓存，跳过 PDF 解析与模型优化
python scripts/ingest_rag.py --product-ids 13-24  # 首批 12 款演示产品
python scripts/ingest_rag.py --product-ids 25-48  # 第二批 24 款演示产品
```

详细的数据一致性与失败恢复策略见 [`agentService/scripts/README.md`](../agentService/scripts/README.md)。

### 5. 启动前端

```bash
cd frontend
npm install
npm run dev
```

开发服务器默认运行在 <http://127.0.0.1:5173>，`/api` 通过 Vite 代理转发到后端。可在 `frontend/.env` 配置 `VITE_BACKEND_HOST`、`VITE_BACKEND_PORT`。演示账号默认为 `test` / `test123`（可通过 `VITE_DEMO_ACCOUNT` / `VITE_DEMO_PASSWORD` 覆盖）；`01-init-biz-schema.sql` 中 `demo` 种子行仅含占位密码哈希，不能用于登录。

---

## 历史复现验证记录

以下为较早版本的验证记录（当时对应早期 V25 阶段）：Windows + Docker Desktop（Compose v2），`cp .env.example .env` 后填入 `DASHSCOPE_API_KEY`，单次执行 `docker compose up -d --build` 完成。现行版本已新增 V28 迁移、Alembic 演进与 `data/` 卷挂载解耦，工作台支持密钥与角色鉴权手工输入；该历史记录不代表后续重构重新完成了全栈容器联调。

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
- `minio` 的 `mc ready local` healthcheck 通过；前端默认端口 5173 避开 80 端口冲突。
- 实时模型对话链路与 Milvus 服务端重排未在该次记录中取证。
