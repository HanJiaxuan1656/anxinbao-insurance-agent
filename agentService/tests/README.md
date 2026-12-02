# 后端回归测试

在 `agentService` 目录使用项目现有 Python 环境执行：

```powershell
.\venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -v
```

测试使用标准库 `unittest` 及项目已有依赖，不需要额外安装 pytest。默认运行时数据库、模型和 Milvus 的外部调用均由离线替代对象隔离，不会修改实际业务数据或重新导入知识库；真实 PostgreSQL 的可选验收需显式设置下述独立测试连接。

覆盖范围包括：

- 聊天前置校验、同会话互斥、SSE 消息与错误事件、心跳、断流和取消后的清理。
- 会话标题和 UUID 校验、更新时间，以及元数据和 Checkpointer 的事务删除。
- 产品空值、HTTP 与工具参数约束、方案重复产品、金额精度和产品状态校验。
- 个人画像查询的用户范围、非空画像筛选、来源及排序，以及新会话首次模型调用前自动查询、同会话不重复查询、失败重试和 Checkpointer 恢复。
- 方案删除工具的明确范围、用户隔离、幂等结果、明细级联删除及失败回滚；拒绝旧的画像清空参数。此项使用真实内存 SQLite 执行仓储 SQL。
- 连接池超时配置、应用部分启动失败和关闭失败时的资源清理。
- RAG 导入无副作用、首次建库后刷新 schema、锁内创建向量客户端及入库失败补偿。
- PDF 原文逐物理页提取、正文字符/空白/脚注保留、文件与页哈希，以及加密、任一空文本页、提取 warning/异常的拒绝；导入路径不构造文档解析或条款整理模型。
- PDF 归档按哈希写入、已存在文件核验、缺失/篡改/读取变化拒绝与原始 PDF HTTP 接口；普通条款工具在发送模型和前端引用前排除归档失效来源。
- 条款修订准备/发布隔离、总数与逐父块向量完整性检查、导入中文件变更、取消及提交回执不明时保留安全数据；四种检索模式仅召回活动修订，并在网络请求后复查。
- 相同历史父块的整份条款换版失效、缓存不复用旧修订/legacy，错 PDF/物理页或篡改原文身份后的来源拒绝；旧确认卡拒绝及正式保存会话内的锁定来源与归档核验。
- findings 和 supported 复核只能引用完整原文身份与连续逐字正文，不能用 retrieval_text、整理摘要或缺少原文身份的 reviewer 追加来源放行；同 ref 按完整 canonical 快照比较。
- 同一回答多次条款检索的引用不覆盖；草稿按数据库回填名称和险种，产品变更后不能静默保存。
- 草稿版本与当前中断一致性、过期和已完成确认的 HTTP 409、检查失败时的锁释放，以及真实 InMemorySaver 的双标签页/确认/重放闭环。
- 人工服务草稿只读生成、父图独立确认、修改/取消、跨流程拒绝、工单唯一键重放、用户隔离与电话/短保单号脱敏；HTTP 创建入口复用确认边界，422 错误不回显敏感输入。
- RAG 四模式检索的产品过滤、候选预算、父块顺序去重、单路 BM25 不调用 Embedding，以及查询专用客户端初始化不创建/加载 collection 或 index。
- 评测标签复核保护、来源哈希与证据审计、跨产品/文件证据拒绝、Hit/标注证据 Recall/MRR 指标、错误/缺失分母、超时取消，以及 CLI 离线校验、结果重算、数据版本漂移和输出不覆盖。

这些测试验证应用逻辑和驱动调用边界；真实 PostgreSQL、Milvus 和模型服务的联调及负载测试需在独立测试环境执行。

`collaboration_fixtures.py` 的来源 fixture 独立保存原始页文本/哈希和归档字节关系；集成测试只替换仓储及归档存储边界，保留真实的来源/复核/确认守卫。修改一行的 page_number 或 source_sha256 不会修改 fixture 的权威页关系，不能靠重新计算 content_hash 放行伪造来源。

原文与来源守卫可分别定向运行：

```powershell
.\venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -p test_pdf_provenance.py -v
.\venv\Scripts\python.exe -X utf8 -B -m unittest tests.test_claim_evidence tests.test_source_reuse tests.test_collaboration -v
```

本地 PDF 提取检查、离线工作流回归和独立数据库事务验收属于不同范围，不能互相替代；原文提取边界及本地文件检查记录见 [PDF 原文溯源](../../docs/pdf-original-provenance.md)。

评测工具使用说明见 `docs/rag-evaluation.md`。离线行为测试的分数只用于验证指标实现，不是项目真实检索效果。

## 可选：独立 PostgreSQL 事务验收

`test_revision_database.py` 默认跳过。仅对隔离测试数据库显式设置 `CLAUSE_REVISION_TEST_DSN` 后运行；它不使用业务数据库连接配置。测试账号需要建表、创建和删除自身随机 schema 的权限。每个测试创建独立 `test_clause_revision_*` schema，结束后清理该 schema；不要把变量指向生产数据库。

```powershell
$env:CLAUSE_REVISION_TEST_DSN = 'postgresql://<测试账号>:<测试密码>@127.0.0.1:<测试端口>/<独立测试库>'
try {
    .\venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -p test_revision_database.py -v
} finally {
    Remove-Item Env:CLAUSE_REVISION_TEST_DSN
}
```

验收使用 V17/V18 迁移、真实仓储 SQL 和数据库约束，检查跨产品修订拒绝、原文身份与物理页完整性、发布 CAS、回滚后保留活动版本、legacy 历史隔离，以及通过数据库锁等待观察发布与保存的两种交错顺序。它不调用真实模型或 Milvus；完整导入与检索仍需在部署测试环境验收。
