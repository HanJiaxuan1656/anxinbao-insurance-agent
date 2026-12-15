# 数据库增量迁移

首次初始化与存量升级走两条路径：

- **空库（首次 `docker compose up`）**：compose 将 `deploy/postgres/init/` 只读挂载到 `/docker-entrypoint-initdb.d`，PostgreSQL 初始化数据目录时按文件名顺序执行 `01-init-biz-schema.sql`、`02-init-agent-schema.sql`、`03-seed-demo-data.sql`。`01` 和 `02` 已包含 V15 至 V19 的变更。
- **已初始化的库**：`initdb.d` 不会再次执行，按版本号顺序执行本目录脚本补齐增量字段与索引。

## 脚本清单

| 文件 | 对应 init SQL 编号段 | 内容 |
| --- | --- | --- |
| [`V15__human_handoff_tickets.sql`](V15__human_handoff_tickets.sql) | `V15__human_handoff_tickets.sql` | 人工服务工单表、客服处理字段、状态约束重建、3 个索引 |
| [`V16__claim_review_and_agent_handoff.sql`](V16__claim_review_and_agent_handoff.sql) | `V16__claim_review_and_agent_handoff.sql` | `claims` 的 `thread_id` / `draft_id` / `review_note` / `reviewed_at`、幂等唯一索引与状态索引 |
| [`V17__insurance_plan_confirmations.sql`](V17__insurance_plan_confirmations.sql) | `V17__insurance_plan_confirmations.sql` | 方案确认回执表，使用 `(thread_id, draft_id)` 复合主键，删除方案时保留回执 |
| [`V18__plan_item_pending_payment.sql`](V18__plan_item_pending_payment.sql) | `V7__insurance_plans.sql` 的方案明细状态约束 | 允许 `applying`，根据待支付订单修复方案和明细状态 |
| [`V19__catalogue_claims_rag.sql`](V19__catalogue_claims_rag.sql) | `01` 的产品模板与理赔表、`02` 的导入清单 | 修正 2、10 号标准计划和模拟定价配置，新增 `claims.incident_at` 和 `rag_ingestion_manifest` |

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
```

脚本可重复执行。V15 的状态约束新枚举是旧枚举的超集，重建不会与存量数据冲突。

**已升级到 V18 的库只需执行 V19。** 更早版本按顺序补齐缺少的脚本。先备份数据库，暂停写入与导入任务，执行迁移后再启动新版 `rag-init` 和后端。PowerShell 可从仓库根目录运行以下命令，连接参数按本地数据库设置填写。

```powershell
psql -h localhost -U insurance -d insurance -v ON_ERROR_STOP=1 -f .\deploy\postgres\migrations\V19__catalogue_claims_rag.sql
```

V19 保留历史订单、报价、保单和理赔记录，旧理赔的出险时间留空。内置的 2、10 号模板升级到 `2026-12-15.v2`。旧报价或待支付订单如缺少当前必填字段、使用已停用的计划编号或不符合产品限制，需要重新试算，待支付订单可先取消。已完成订单仍返回原保单。

V19 仅创建空的知识库导入清单。旧数据无法证明向量完整，首次运行 `--prefer-optimized --if-empty` 会重新向量化所选产品，可能产生 Embedding 费用。后续重启仅补导有变化或缺失的产品。可先用 `--product-ids` 在测试环境核对一款产品。

V18 重建方案明细状态约束，旧约束会拒绝写入 `applying`。

V18 仅在同一份订单明细或推荐快照中存在完整关联、其余编号无冲突，且用户和产品相符时，将对应的未投保明细更新为投保中。脚本保留已投保状态，不改动订单或保单。无法核实的关联由运行时拦截支付并保护相关方案。若旧版迁移曾将冲突明细置为投保中，重新执行脚本不会自动释放，需人工核对。重复待支付订单需在「我的订单」取消多余订单后再支付。已删除方案无法凭订单快照恢复，原订单可取消后重新试算。只有已投保标记而没有交易记录的历史数据需单独核对，查询接口不会自动补单。

新版下单使用完整投保信息的摘要核对重复请求。旧版订单仅有按部分字段计算的摘要，无法还原完整输入。升级后再次调用建单接口重放旧请求可能收到 `409 ORDER_CONFLICT`。用户可在「我的订单」核对原订单并继续支付或取消，原订单无需重新创建。

旧版保存的方案没有记录来源草稿，V17 不会猜测关联或合并历史方案。若旧版在提交后发生过故障，重放相关检查点前需先核对业务记录。

## 设计选择

不引入 Alembic：迁移与首次初始化共用同一套 SQL 方言和幂等写法，与 compose 的 `initdb.d` 机制同构；执行不需要 Python 环境或额外依赖；脚本可重复执行且顺序由文件名确定。

## 边界

`01-init-biz-schema.sql` 中另有 `policies` 表引入时对 `claims` 的 `policy_id` / `claim_number` 增量语句及对应索引，位于 V16 编号段之前且无独立版本号，属于首次库结构的一部分，未单独析出。

首次初始化和增量迁移需保持一致。已删除方案的回执仍用于拦截旧草稿，恢复检查点时应一并保留相应的业务回执。
