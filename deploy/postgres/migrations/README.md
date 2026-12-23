# 数据库增量迁移

> **单一演进源头约定**：`V15..V28` 为历史归档迁移脚本，仅用于兼容存量库升级；后续任何新增表结构变更**只编写 `agentService/alembic/versions/` 迁移**，不再双写手工 SQL `V29+`。CI 通过 `agentService/scripts/check_schema_drift.py` 校验 `Base.metadata` 与 SQLite 测试 DDL / PostgreSQL 初始化库结构一致性。

**V28** 在 V27 基础上运行 `psql -1 -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V28__user_token_version.sql` 或从已标记 V27 的库执行 `alembic upgrade head`。该脚本为 `users` 增加 `token_version` 列（默认 1），JWT 签发时写入 `ver` claim，登出时递增，使已签发令牌即时失效。执行后需重新签发所有活跃会话的令牌。

**V27** 在 V26 基础上运行 psql -1 -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V27__rag_previous_manifest.sql 或从已标记 V26 的库执行 alembic upgrade head。先升级全部检索端，再启动新导入。python scripts/ingest_rag.py --restore-previous 16 在回收前交换产品 16 的当前版与上一版。先停止自动导入，防止按现有文件立即重建。--preview-prune 只预览，--if-empty --prune-orphan-parents 会先检查并补齐导入，默认距上次发布 24 小时后才可清理。

首次初始化与存量升级走两条路径：

- **空库（首次 `docker compose up`）**：compose 将 `deploy/postgres/init/` 只读挂载到 `/docker-entrypoint-initdb.d`，PostgreSQL 初始化数据目录时按文件名顺序执行 `01-init-biz-schema.sql`、`02-init-agent-schema.sql`、`03-seed-demo-data.sql`。`01` 和 `02` 已包含 V15 至 V28 的变更与全量 48 款产品规则种子；完成初始化后可通过 `agentService/` 内的 Alembic 执行 `alembic stamp head` 纳入版本追踪。**注意：纯空白库严禁跳过 `01~03` 初始化直接执行 `alembic upgrade head`**——`0001_v25_baseline` 会拒绝在没有产品表的空库上直接升级。
- **已初始化的库**：`initdb.d` 不会再次执行，请先按版本号顺序执行本目录 SQL 迁移脚本补齐增量字段、外键与规则数据。若接入 Alembic 增量升级：**存量库（V24 及更早）必须先手工执行至 [V25](V25__architecture_normalization.sql) 完成规则种子填充与订单外键回填，确认通过校验后再执行 `alembic stamp 0001_v25_baseline && alembic upgrade head`**（迁移脚本 `0002` 已内置前置校验，发现未完成 V25 存量回填时会主动中止升级）。

## 脚本清单

| 文件 | 对应 init SQL 编号段 | 内容 |
| --- | --- | --- |
| [`V15__human_handoff_tickets.sql`](V15__human_handoff_tickets.sql) | `V15__human_handoff_tickets.sql` | 人工服务工单表、客服处理字段、状态约束重建、3 个索引 |
| [`V16__claim_review_and_agent_handoff.sql`](V16__claim_review_and_agent_handoff.sql) | `V16__claim_review_and_agent_handoff.sql` | `claims` 的 `thread_id` / `draft_id` / `review_note` / `reviewed_at`、幂等唯一索引与状态索引 |
| [`V17__insurance_plan_confirmations.sql`](V17__insurance_plan_confirmations.sql) | `V17__insurance_plan_confirmations.sql` | 方案确认回执表，使用 `(thread_id, draft_id)` 复合主键，删除方案时保留回执 |
| [`V18__plan_item_pending_payment.sql`](V18__plan_item_pending_payment.sql) | `V7__insurance_plans.sql` 的方案明细状态约束 | 允许 `applying`，根据待支付订单修复方案和明细状态 |
| [`V19__catalogue_claims_rag.sql`](V19__catalogue_claims_rag.sql) | `01` 的产品模板与理赔表、`02` 的导入清单 | 修正 2、10 号标准计划和模拟定价配置，新增 `claims.incident_at` 和 `rag_ingestion_manifest` |
| [`V20__claim_amounts.sql`](V20__claim_amounts.sql) | `01` 的理赔表 | 拆分申请金额和核定金额，单独保留来源不明的旧值 |
| [`V21__unique_order_quote.sql`](V21__unique_order_quote.sql) | `01` 的订单索引 | 同一用户的单产品报价最多关联一笔未取消订单 |
| [`V22__claim_request.sql`](V22__claim_request.sql) | `01` 的理赔表 | 增加个人中心报案请求编号、内容指纹和按用户隔离的部分唯一索引 |
| [`V23__plan_change_receipts.sql`](V23__plan_change_receipts.sql) | `01` 的方案确认回执 | 增加方案修改和删除的操作指纹，已有回执保持不变 |
| [`V24__rag_source_manifest.sql`](V24__rag_source_manifest.sql) | `02` 的导入清单 | 增加源文件与处理配置的输入摘要，在 PDF 解析和模型优化之前判断完整性 |
| [`V25__architecture_normalization.sql`](V25__architecture_normalization.sql) | `01` 的规则表与订单、`02` 的外键 | 创建并填充全部 48 款产品的结构化年龄与承保规则表 `product_underwriting_rules`，为 `orders` 增加 `quote_id` / `plan_id` / `plan_item_id` 显式外键并回填，补齐 `chat_threads` / `parent_chunks` 外键及迁移后硬校验 |
| [`V26__normalize_rules_and_audit.sql`](V26__normalize_rules_and_audit.sql) | `01` 的规则列、角色与审计表 | 补全 `product_underwriting_rules.occupation_options` 与 1..48 号产品完整 `periods`（替代文案正则），为 `users` 增加 `role` 角色字段，新增工作台审计日志表 `agent_audit_logs`（对应 Alembic `0002_v26_rules_rbac_audit`） |
| [V27](V27__rag_previous_manifest.sql) | `02` 的清单表 | 新增上一版条款清单快照，支持校验后回切 |
| [V28](V28__user_token_version.sql) | `01` 的用户表 | 为 `users` 增加 `token_version`，支持 JWT 服务端登出撤销（对应 Alembic `0004_user_token_version`） |

## 从 V25 升级

V25 库部署新版后端前请依次执行 [V26](V26__normalize_rules_and_audit.sql)、[V27](V27__rag_previous_manifest.sql) 和 [V28](V28__user_token_version.sql)（或在 `agentService` 目录执行 `alembic stamp 0001_v25_baseline && alembic upgrade head`）：

- 补全 1..48 号产品的结构化 `occupation_options` 与 `periods`，`pricing/terms.py` 将直接优先读取结构化字段；
- 为 `users` 新增 `role` 字段（默认 `'user'`，支持 `'agent'` / `'admin'` 登录后台工作台）；
- 新增 `agent_audit_logs` 审计日志表，记录每次工单与理赔状态流转操作；
- 新增 `users.token_version` 列，签发令牌携带版本号，登出后递增使旧令牌失效，执行后需重新登录。

## 从 V24 升级

部署新版后端前**必须**执行 [V25](V25__architecture_normalization.sql)，否则会因缺少 `product_underwriting_rules` 表或 `orders` 新增外键列而启动/查询报错。

- V25 会先核对并创建唯一索引 `uk_orders_active_quote_v2` 及外键约束；若历史库存在同一用户同一报价的多笔非取消订单，或存在孤儿 `chat_threads.user_id` / `parent_chunks.product_id`，脚本会直接 `RAISE EXCEPTION` 中止迁移，避免带病上线。
- 脚本末尾内置完整性校验（验证 1~48 号产品规则齐全且唯一索引存在）。升级前后也可按下方校验语句手工核对。

迁移前预检冲突订单（应返回 0 行）：

```sql
SELECT user_id, COALESCE(quote_id, quote_ids[1]) AS effective_quote_id, count(*)
FROM orders
WHERE status <> 'cancelled'
  AND (quote_id IS NOT NULL OR cardinality(quote_ids) = 1)
GROUP BY 1, 2
HAVING count(*) > 1;
```

迁移后校验（应返回 `rule_count = 48`、`aged_count = 48`，且三个索引均为非空 regclass）：

```sql
SELECT
  count(*) FILTER (WHERE product_id BETWEEN 1 AND 48) AS rule_count,
  count(*) FILTER (WHERE product_id BETWEEN 1 AND 48 AND age_min IS NOT NULL AND age_max IS NOT NULL) AS aged_count,
  to_regclass('uk_orders_active_quote_v2') AS active_quote_uk,
  to_regclass('idx_orders_quote_id') AS quote_id_idx,
  to_regclass('idx_orders_plan_item_status') AS plan_item_idx
FROM product_underwriting_rules;
```

## 从 V23 升级

先执行 [V24](V24__rag_source_manifest.sql)，再更新后端和 RAG 导入任务。脚本可重复执行，旧清单的 `input_hash` 保持空值，不猜测历史输入版本。首次 `--if-empty` 会重新构建这些产品并写入输入摘要，可能产生 Embedding 费用；开启 `--prefer-optimized` 可复用有效 PDF 缓存。后续输入摘要、父块与向量均吻合时，在调用 MinerU 或整篇优化模型之前跳过。

Compose 将新生成的优化缓存保存在 `rag_optimized_data` 命名卷，镜像中随附的缓存仍可在核验后回退使用。

## 从 V21 升级

先备份并暂停写入，依次执行 [V22](V22__claim_request.sql)、[V23](V23__plan_change_receipts.sql)、[V24](V24__rag_source_manifest.sql)，再一起更新后端和前端。脚本均可重复执行，不回填旧案件的请求编号，也不修改原方案和明细。

- 个人中心报案必须传 `client_request_id`（UUID）。网络重试复用原编号，用户主动另行报案使用新编号。对话报案仍由服务端签发草稿编号。
- 工单处理和理赔审核必须将原始 `updated_at` 作为 `expected_updated_at` 提交，不要截掉微秒。缺少版本返回 422，旧版本返回 409。
- 新的方案变更确认必须携带卡片的 `operation` 和 `draft_id`。首次保存的回执仍记录 `plan_id`，修改和删除的回执记录 `change_fingerprint`，不占用原方案编号。

## 执行方式

在仓库根目录，按版本号顺序执行：

```bash
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -f /dev/stdin < deploy/postgres/migrations/V15__human_handoff_tickets.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -f /dev/stdin < deploy/postgres/migrations/V16__claim_review_and_agent_handoff.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V17__insurance_plan_confirmations.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V18__plan_item_pending_payment.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V19__catalogue_claims_rag.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V20__claim_amounts.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V21__unique_order_quote.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V22__claim_request.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V23__plan_change_receipts.sql

docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V24__rag_source_manifest.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -1 -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V25__architecture_normalization.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -1 -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V26__normalize_rules_and_audit.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -1 -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V27__rag_previous_manifest.sql
```

若 PostgreSQL 直接运行在本机，使用 `psql` 客户端依次指定文件路径即可：

```bash
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -f deploy/postgres/migrations/V15__human_handoff_tickets.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -f deploy/postgres/migrations/V16__claim_review_and_agent_handoff.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V17__insurance_plan_confirmations.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V18__plan_item_pending_payment.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V19__catalogue_claims_rag.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V20__claim_amounts.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V21__unique_order_quote.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V22__claim_request.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V23__plan_change_receipts.sql

psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V24__rag_source_manifest.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -1 -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V25__architecture_normalization.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -1 -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V26__normalize_rules_and_audit.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -1 -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V27__rag_previous_manifest.sql
```

脚本可重复执行。V15 的状态约束新枚举是旧枚举的超集，重建不会与存量数据冲突。

**V19 库依次执行 V20 至 V28。运行过早期 V20 的库也请按此顺序执行，并核对下方历史金额说明。** 已有 `claims.legacy_amount` 的 V20 库从 V21 开始执行。已有 V21 库依次执行 V22 至 V28，已有 V23 库依次执行 V24 至 V28，已有 V24 库执行 V25、V26、V27、V28，已有 V25 库执行 V26、V27 和 V28，已有 V26 库执行 V27 和 V28，已有 V27 库执行 V28（或执行 `alembic stamp 0001_v25_baseline && alembic upgrade head`）。更早版本按顺序补齐缺少的脚本。先备份数据库，暂停写入与导入任务，再执行迁移。PowerShell 可从仓库根目录运行下方命令，按本地数据库设置填写连接参数。

```powershell
psql -h localhost -U insurance -d insurance -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V20__claim_amounts.sql
if ($LASTEXITCODE -ne 0) { throw 'V20 执行失败' }
psql -h localhost -U insurance -d insurance -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V21__unique_order_quote.sql
if ($LASTEXITCODE -ne 0) { throw 'V21 执行失败' }
psql -h localhost -U insurance -d insurance -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V22__claim_request.sql
if ($LASTEXITCODE -ne 0) { throw 'V22 执行失败' }
psql -h localhost -U insurance -d insurance -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V23__plan_change_receipts.sql
if ($LASTEXITCODE -ne 0) { throw 'V23 执行失败' }
psql -h localhost -U insurance -d insurance -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V24__rag_source_manifest.sql
if ($LASTEXITCODE -ne 0) { throw 'V24 执行失败' }
psql -h localhost -U insurance -d insurance -1 -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V25__architecture_normalization.sql
if ($LASTEXITCODE -ne 0) { throw 'V25 执行失败' }
psql -h localhost -U insurance -d insurance -1 -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V26__normalize_rules_and_audit.sql
if ($LASTEXITCODE -ne 0) { throw 'V26 执行失败' }
psql -h localhost -U insurance -d insurance -1 -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V27__rag_previous_manifest.sql
if ($LASTEXITCODE -ne 0) { throw 'V27 执行失败' }
psql -h localhost -U insurance -d insurance -1 -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V28__user_token_version.sql
if ($LASTEXITCODE -ne 0) { throw 'V28 执行失败' }
```

### V20 历史理赔金额

旧库只保存一个金额，审核中、驳回或退回重审时可能已被覆盖。V20 仅把 `submitted` 且 `reviewed_at` 为空的旧值认作申请额，把 `approved` 和 `paid` 的旧值认作核定额。其余旧值存入 `legacy_amount` 供核对，申请额显示“未记录”。迁移保留原状态、处理时间和备注，重跑不会重新分类。新案件的 `requested_amount` 在重审时保持不变。升级后应同时发布前后端。

**已执行早期 V20 的库**会收到警告。新版 V20 只添加历史留存列，无法仅凭当前状态判断哪些申请额已被旧脚本错标。以下校正仅适用于有同一数据库升级前备份的情况。请先在隔离库核对。没有可靠备份时保留现有数据，逐案核实，避免按状态批量清空。

1. 在恢复到独立数据库的 V19 备份上，用 `psql` 导出旧案，妥善保管导出文件。

```sql
\copy (SELECT id, user_id, status, amount, reviewed_at FROM claims) TO 'claims-before-v20.csv' CSV HEADER
```

2. 从仓库根目录启动目标库 `psql`，在同一连接内依次导入、预览、确认匹配范围后运行[校正脚本](../maintenance/reconcile_early_v20.sql)。文件路径按实际位置调整。仅处理用户和案件编号都匹配、现申请额与备份旧值相同且来源不明的记录。已重新核定的金额、已更正的不同申请额和备份后创建的原生案件保持不变。若人工确认的金额恰好与旧值相同，执行前从临时表排除这类记录。

```sql
\set ON_ERROR_STOP on
CREATE TEMP TABLE claims_before_v20 (
    id uuid PRIMARY KEY, user_id bigint, status text, amount numeric(14,2), reviewed_at timestamptz
);
\copy claims_before_v20 FROM 'claims-before-v20.csv' CSV HEADER
SELECT c.id, b.status, c.requested_amount, c.approved_amount
FROM claims AS c JOIN claims_before_v20 AS b USING (id, user_id)
WHERE (b.status IN ('reviewing', 'rejected') OR (b.status='submitted' AND b.reviewed_at IS NOT NULL))
  AND c.requested_amount=b.amount AND c.legacy_amount IS NULL;
-- 确认预览结果后再执行下一行。
\i deploy/postgres/maintenance/reconcile_early_v20.sql
```

### V21 报价重复检查

`uk_orders_active_quote` 限制同一用户、同一单产品报价最多有一笔未取消订单。历史数据冲突时脚本会警告并保留原记录，此时索引尚未建立。新版应用仍会锁定报价并拦截重复下单与支付。用下列查询核对冲突，待支付订单通过“我的订单”取消多余记录。已出单的重复记录应交由业务人员核实，脚本不会改写保单。处理完后重跑 V21，确认索引存在。

```sql
SELECT user_id, quote_ids, array_agg(order_number ORDER BY created_at) AS order_numbers
FROM orders WHERE status <> 'cancelled' AND cardinality(quote_ids) = 1
GROUP BY user_id, quote_ids HAVING count(*) > 1;
SELECT to_regclass('uk_orders_active_quote');
```

### 其他升级注意事项

旧版待支付订单若缺少当前产品要求的明确健康告知或成年监护人年龄，需取消后重新投保。免健康告知产品无需补填。已签发保单和已完成订单不受影响。

含性别报价的待支付订单还需要被保人性别与核验来源快照。旧订单缺少该证据，或证件性别与报价不符时，支付会提示取消后重新投保；已完成订单仍返回原保单。居民身份证自动识别性别，其他证件由用户明确选择并与报价核对。

注册新增用户名和邮箱交叉冲突校验，跨 worker 注册使用事务锁串行检查。历史冲突不会自动改名；自动登录遇到歧义返回 `409 AMBIGUOUS_LOGIN_ACCOUNT`，在登录框选择“用户名”或“邮箱”（API 的 `login_type`）后重试。

V19 保留历史订单、报价、保单和理赔记录，旧理赔的出险时间留空。内置的 2、10 号模板升级到 `2026-12-15.v2`。旧报价或待支付订单如缺少当前必填字段、使用已停用的计划编号或不符合产品限制，需要重新试算，待支付订单可先取消。已完成订单仍返回原保单。

V19 仅创建空的知识库导入清单。旧数据无法证明向量完整，首次运行 `--prefer-optimized --if-empty` 会重新向量化所选产品，可能产生 Embedding 费用。后续重启仅补导有变化或缺失的产品。可先用 `--product-ids` 在测试环境核对一款产品。

V18 重建方案明细状态约束，旧约束会拒绝写入 `applying`。

V18 仅在同一份订单明细或推荐快照中存在完整关联、其余编号无冲突，且用户和产品相符时，将对应的未投保明细更新为投保中。脚本保留已投保状态，不改动订单或保单。无法核实的关联由运行时拦截支付并保护相关方案。若旧版迁移曾将冲突明细置为投保中，重新执行脚本不会自动释放，需人工核对。重复待支付订单需在「我的订单」取消多余订单后再支付。已删除方案无法凭订单快照恢复，原订单可取消后重新试算。只有已投保标记而没有交易记录的历史数据需单独核对，查询接口不会自动补单。

新版下单使用完整投保信息的摘要核对重复请求。旧版订单仅有按部分字段计算的摘要，无法还原完整输入。升级后再次调用建单接口重放旧请求可能收到 `409 ORDER_CONFLICT`。用户可在「我的订单」核对原订单并继续支付或取消，原订单无需重新创建。

旧版保存的方案没有记录来源草稿，V17 不会猜测关联或合并历史方案。若旧版在提交后发生过故障，重放相关检查点前需先核对业务记录。

## 设计选择

历史版本 `V15..V25` 保留在 `deploy/postgres/migrations/` 以兼容手工 SQL 执行链路；从 `V26` 起同时提供 `agentService/alembic` 版本链（`0001_v25_baseline` -> `0002_v26_rules_rbac_audit`），新环境既可走 Docker `initdb.d` 初始化，也可通过 Alembic 演进结构。

## 边界

`01-init-biz-schema.sql` 中另有 `policies` 表引入时对 `claims` 的 `policy_id` / `claim_number` 增量语句及对应索引，位于 V16 编号段之前且无独立版本号，属于首次库结构的一部分，未单独析出。

首次初始化和增量迁移需保持一致。已删除方案的回执仍用于拦截旧草稿，恢复检查点时应一并保留相应的业务回执。
