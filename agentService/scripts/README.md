# RAG 知识库导入

`ingest_rag.py` 读取状态为 `active` 的保险产品，将 `data/kb/` 中产品 `clause_name` 对应的条款导入知识库。

## 条款文件类型

| 后缀 | 解析 | 整篇优化 | 说明 |
| --- | --- | --- | --- |
| `.pdf` | MinerU | 调用模型一次，修复 PDF 表格解析错乱 | 真实条款 PDF，优化后保存最终 Markdown 到 `data/optimized/`。 |
| `.md` | 直接读取 UTF-8 文本 | 跳过 | 人工编写的演示条款，本身已是按章节组织的结构化正文；不产生模型调用。 |

两种类型后续共用同一套父子块切分、PostgreSQL 父块写入、Milvus 向量写入与失败补偿流程。`.md` 文本同样会保存一份到 `data/optimized/`，便于核对最终入库正文（导入过程不生成其他中间缓存文件）。

## 命令与产品筛选

```bash
cd agentService
python scripts/ingest_rag.py                     # 导入全部 active 产品
python scripts/ingest_rag.py --prefer-optimized  # 优先复用 data/optimized/*.md，跳过 PDF 解析与模型优化
python scripts/ingest_rag.py --prefer-optimized --if-empty  # 按产品核验并补导（容器初始化用）
python scripts/ingest_rag.py --product-ids 13-24  # 首批 12 款演示产品
python scripts/ingest_rag.py --product-ids 25-48  # 第二批 24 款演示产品
python scripts/ingest_rag.py --product-ids 13,15,20
```

`--product-ids` 支持逗号分隔的单个 ID 与闭区间（如 `13-24`），会自动去重并按 ID 升序处理；单个区间跨度上限为 1000。不传该参数时行为与旧版一致，导入全部 active 产品。指定的 ID 不存在或状态非 `active` 时直接报错，不静默跳过。

`--if-empty` 在解析前逐产品核验输入摘要、父块与向量。`input_hash` 覆盖原条款字节、文件名、处理与切分版本、有效优化配置和 Embedding 模型；`content_hash` 继续保留实际 Markdown 与子块的输出摘要。输入摘要一致、父块齐全、清单内每个父块的向量数都吻合时，直接跳过，不调用 MinerU 或整篇优化模型。条款或处理配置变化、导入中断、父块或向量丢失时会重建。查询服务报错会中止本次任务，修复后用原命令重试。省略 `--if-empty` 会强制重建所选产品。

升级旧库时按[迁移说明](../../deploy/postgres/migrations/README.md)补齐至 V27。没有清单或缺少输入摘要的产品，首次运行时重建并消耗 Embedding 额度；后续完整产品在解析前跳过。需要重建 PDF 时，可配合 `--prefer-optimized` 复用有效缓存。替换 PDF 且没有匹配缓存时需要有效的 `MINERU_TOKEN`，可用 `--product-ids` 单独导入该产品。

`--prefer-optimized` 或 `RAG_PREFER_OPTIMIZED=true` 开启缓存。每份 PDF 对应同名 `.md` 和 `.meta.json`。导入前核对 PDF 原始字节、规范换行后的 Markdown 正文、优化提示词的 SHA-256，以及解析流程版本。任意一项不匹配、文件缺失或损坏都会重新解析并优化，缺少 MinerU 凭据时中止。修改解析逻辑时同步更新 `parser_version`。切换嵌入模型仅使向量清单失效。

Compose 默认启用缓存，`rag-init` 传 `--if-empty`，生成缓存保存到 `rag_optimized_data:/var/cache/hm-insurance/optimized`。该卷不遮住镜像的 `data/optimized/`，持久缓存缺失或无效时仍可核验并回退到镜像缓存。手动运行时 `--no-prefer-optimized` 和 `--prefer-optimized` 优先于环境变量。

`--if-empty` 与缓存开关相互独立：即使关闭缓存，已完整且输入未变化的产品仍在解析前跳过。要强制重新解析 PDF，手动运行时同时省略 `--if-empty` 并传 `--no-prefer-optimized`。新环境首次入库或缺块重建时，仓库随附的有效缓存可免去 MinerU 和生成模型调用，Embedding 仍可能产生费用。

### 新环境复现前置条件

拉取仓库后使用 `python scripts/ingest_rag.py --prefer-optimized` 直接入库，无需 `MINERU_TOKEN` 也不消耗生成类大模型额度，但目标环境仍需事先就绪：

1. **PostgreSQL 16**：已执行 [`deploy/postgres/init/01-init-biz-schema.sql`](../../deploy/postgres/init/01-init-biz-schema.sql)（含 48 款产品记录）与 [`02-init-agent-schema.sql`](../../deploy/postgres/init/02-init-agent-schema.sql)（含 `parent_chunks` 和 `rag_ingestion_manifest` 表）。
2. **Milvus 3.0**：可正常连接 `MILVUS_HOST:MILVUS_PORT`（默认 `127.0.0.1:19530`）。
3. **`agentService/.env` 必填项**：配置 `APP_NAME`、`DASHSCOPE_API_KEY`、`DASHSCOPE_BASE_URL`、`EMBEDDING_MODEL` 与 `RERANKER_MODEL`（向量化固定依赖阿里百炼 Embedding，`MINERU_TOKEN` 可留空）。

## 更新顺序

每个产品依次执行：

1. 校验条款路径并计算输入摘要。使用 `--if-empty` 时先取得全局事务锁，核验清单、父块与向量；全部完整就返回，不解析条款。需要重建时，`.pdf` 在开启缓存后先校验缓存，未命中才调用 MinerU；`.md` 直接读取，空内容立即报错。
2. 未跳过优化的 `.pdf` 将整份 Markdown 提交给模型优化一次，输出须为非空文本且 `finish_reason` 为 `stop`，截断或异常响应会停止入库；`.md` 原文件跳过该步骤，原样作为最终正文。
3. 切分父子块，拒绝空的切分结果。
4. 强制重建模式在解析后取得 PostgreSQL 全局事务锁；`--if-empty` 模式继续持有第 1 步的锁。Milvus 实例在锁内创建，避免空库上的多个导入进程缓存旧 schema；写入前再次核对输入摘要，源文件或处理配置在导入期间变化时停止操作。全部数据库写入和向量更新串行执行。
5. 在独立事务中插入并提交本次父块，保留历史父块。
6. 添加新子块，检查返回数量，并使用 Milvus `Strong` 一致性查询核对实际数量。
7. 保留线上版本，仅校验新批次。清单更新时保留上一版快照。
8. 逐个核对父块对应的向量数，写入本次成功清单。等待客户端关闭后提交清单并释放事务锁，再处理下一个产品。

锁在事务退出时自动释放。锁连接和父块提交使用两个数据库连接；连接池总容量需至少为 2，当前默认的 `DB_POOL_SIZE=5`、`DB_MAX_OVERFLOW=10` 满足要求。

## 失败和重试

- 解析、模型输出或切分校验失败：不写入父块，也不修改已有向量。
- 父块事务失败：不开始写入新向量，也不修改旧向量。
- 新向量部分写入或校验失败：尝试仅清理本次新父块 UUID 对应的子块，保留旧向量。补偿清理失败会记录异常，原始错误继续向外抛出。
- 清理旧向量失败：保留已经完整写入的新向量及所有父块，报错并停止处理后续产品。
- 历史向量由显式清理任务回收。失败后可重新执行清理。

更新以单个产品为单位；某个产品失败不会撤销此前已经完成的产品。召回前限定已发布清单中的父块 ID，再复核产品归属。每次检索读取一次清单。

## 父块保留规则

父块使用每次新生成的 UUID，作为不可变历史快照保留，不在导入过程中删除。这样即使旧向量延迟消失，或请求已经检索到旧子块但尚未读取父块，对应的正文仍然存在。失败尝试的父块也保留，以覆盖部分向量写入或补偿结果不确定的情况。

这会随导入次数增加 PostgreSQL 中的历史父块数量。在 agentService 下用 `python scripts/ingest_rag.py --preview-prune` 检查数量。`--if-empty --prune-orphan-parents` 会先校验并补齐导入，再在导入锁内删除过期向量，验证成功后删除对应父块。默认宽限 24 小时，从产品发布与父块创建两者中较晚的时间算起。需要回切时先暂停导入和清理，运行 `python scripts/ingest_rag.py --restore-previous 16` 恢复产品 16。回切仅支持保留的上一版。

## 配置和资源

- 固定从 `agentService/.env` 加载配置；显式传入聊天模型服务地址和 embedding 密钥。
- 保留现有 embedding 模型名、`insurance_collection`、`dense`/`sparse` 字段和 900 秒解析超时，需要 V27 的清单结构，无需变更 Milvus collection 结构。
- 入口通过 `AsyncExitStack` 释放资源；初始化或任意关闭步骤失败时，其他已经注册的资源仍会执行清理。
- `RAGPipeline` 使用异步上下文管理器，MinerU 与优化模型改为按需惰性初始化：仅在需要解析未跳过优化的 PDF 时才校验 `MINERU_TOKEN` 并创建 MinerU 客户端（仅导入 `.md`、启动 API 或通过 `--prefer-optimized` 命中已优化 Markdown 文件时可不配置 `MINERU_TOKEN`）；Milvus 实例按产品在咨询锁内创建和关闭。无论初始化失败还是正常退出，均会关闭已创建的 MinerU、聊天模型的同步/异步 HTTP 客户端，以及已创建的 Milvus 同步/异步客户端，最后释放数据库连接池。某个关闭步骤失败不会跳过其他资源。
- `import app.rag` 不会连接外部服务。API 生命周期显式调用 `await init_rag()` 和 `await close_rag()`；查询侧只创建检索所需的资源，不创建 MinerU 或条款优化模型。`retriever` 是稳定代理，初始化前和关闭后调用会抛出明确错误。
- API 可以先于首次知识库导入启动：collection 不存在时检索返回空列表；首次导入创建 collection 后，查询端在后续请求中重新读取字段和检索参数，不需要重启 API，也不会在读取路径中创建索引。

## 整篇优化和输出目录

以下参数均可在 `agentService/.env` 中设置，未设置时使用默认值：

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `RAG_OPTIMIZATION_MAX_TOKENS` | `65536` | 整篇优化的单次模型输出预算。 |
| `RAG_PARSE_TIMEOUT` | `900` | PDF 解析超时秒数。 |
| `RAG_OPTIMIZED_DIR` | `data/optimized` | 优化后的 Markdown 存放目录，相对路径以 `agentService` 为基准。 |
| `RAG_PREFER_OPTIMIZED` | `false` | 是否默认优先复用 `data/optimized/` 中已优化的 Markdown（CLI 参数 `--prefer-optimized` / `--no-prefer-optimized` 优先级更高）。 |

完整模型响应通过检查后，会同步保存 UTF-8 Markdown 文件至 `data/optimized/<条款文件名>.md`；`.md` 条款则直接保存其原文副本；不再保留 PDF 解析中间 JSON。保存采用临时文件替换，避免留下半写入文件。截断、空响应或模型调用失败时不会覆盖本地的成功结果。日志记录输入字符数、输出预算、模型 token 用量、完成原因和 Markdown 保存路径。

---

# 演示账号数据导出

`export_demo_seed.py` 用于将指定演示账号（默认 `test`）在库内的完整业务记录与 LangGraph 对话检查点导出为幂等初始化脚本 [`deploy/postgres/init/03-seed-demo-data.sql`](../../deploy/postgres/init/03-seed-demo-data.sql)，供新环境 `docker compose up` 时开箱即用：

```bash
cd agentService
python scripts/export_demo_seed.py --username test
```

导出内容按外键顺序覆盖 `checkpoint_migrations`、`users`、`insurance_plans`、`insurance_plan_items`、`premium_quotes`、`orders`、`policies`、`claims`、`human_handoff_tickets`、`chat_threads` 以及该用户名下会话的 `checkpoints`、`checkpoint_blobs`、`checkpoint_writes`，并附带 `AsyncPostgresSaver` 建表 DDL 与 `users.id` 序列重置语句（所有写入均带 `ON CONFLICT DO NOTHING`）。

---

# 检索评测复现

`eval_rag.py` 用 30 题基准集 [`docs/evaluation/rag-reviewed-30.jsonl`](../../docs/evaluation/rag-reviewed-30.jsonl) 复现 RAG 检索评测，离线重算与在线重跑共用同一套指标函数：

```bash
cd agentService
python scripts/eval_rag.py --offline             # 从归档逐题记录重算，无需外部服务
python scripts/eval_rag.py --offline --write-report  # 额外覆盖 docs/evaluation/rag-30-4modes-report.md
python scripts/eval_rag.py --live                # 在当前知识库重跑四模式
python scripts/eval_rag.py --live --limit 1      # 只跑首题，接口 smoke 验证
```

- 离线输入为 [`docs/evaluation/results/2026-12-02-rag-30-4modes/records.jsonl`](../../docs/evaluation/results/2026-12-02-rag-30-4modes/records.jsonl)（120 条 = 30 题 × 4 模式），输出与归档 `report.json` 的逐项误差，并把重建报告写到同目录 `report.md`。
- 在线模式需要 `DASHSCOPE_API_KEY`（查询向量化）、Milvus（子块检索与语义重排）与 PostgreSQL（父块回查），使用当前生产配置：collection `insurance_collection`、embedding `qwen3.7-text-embedding-flash`、重排 `qwen3.7-text-rerank`。dense 索引度量由 `describe_index` 动态读取，不写死。
- 结果按时间戳与 git 短 hash 落在 `docs/evaluation/results/<时间戳>-live-<hash>/`，含 `records.jsonl` / `report.json` / `run.json` / `report.md`。
- 指标口径与边界见 [`docs/evaluation/README.md`](../../docs/evaluation/README.md)。归档运行与当前配置的 embedding 不同，两次指标不可直接对比。

---

# 分组多轮端到端回答评测

`eval_e2e.py` 用基准集 [`docs/evaluation/e2e-multiturn-30.jsonl`](../../docs/evaluation/e2e-multiturn-30.jsonl) 采集真实模型对话并可离线重算指标：

```bash
cd agentService
python scripts/eval_e2e.py --self-check                # 合成样例验证计算路径，不代表评测结果
python scripts/eval_e2e.py --collect                  # 真实后端 SSE 分组多轮采集，产生 DashScope 调用成本
python scripts/eval_e2e.py --collect --limit 1        # 单会话组接口验证
python scripts/eval_e2e.py --score                   # 从归档 records.jsonl 重算，无网可跑
python scripts/eval_e2e.py --score --write-report    # 额外写出 docs/evaluation/e2e-multiturn-report.md
```

- `--collect` 使用已启动的测试后端和演示账号。它会调用模型并可能保存方案、创建理赔申请或工单。请使用隔离的测试数据。`--limit` 按会话组截取，同组共享 `thread_id`。
- 每个基准轮结束时立即处理唯一可确认的草稿，含组内最后一轮。出错、缺少 `done`、草稿编号缺失、出现多张卡片、业务类型不符或题目要求先追问时跳过确认。每轮至多提交一次 `approve`，不递归确认。确认记录通过 `parent_id`、`draft_id` 关联原题。
- 新运行目录包含 `benchmark.jsonl`、`records.jsonl` 和 `run.json`，记录采集端源码、模型配置和题库指纹。配置使用限定字段，不写入登录密码或模型密钥。对话与回执可能包含业务信息，分享前请检查并脱敏。
- `--score` 优先使用采集时的题库快照。旧归档的重算结果写入仓库根目录的 `output/evaluation/<运行名>/`，新归档写入对应运行目录。可用 `--run` 指定目录名。`--write-report` 会同时更新正式报告。
- 以题号关联同目录的 `annotations.jsonl`。缺标不推断主观分数。原标注、规则复核、追问与实际办理分别统计，详见[评分口径及历史对照](../../docs/evaluation/README.md#分组多轮端到端回答评测)。
