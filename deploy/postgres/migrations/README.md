# 数据库增量迁移

首次初始化与存量升级走两条路径：

- **空库（首次 `docker compose up`）**：compose 将 `deploy/postgres/init/` 只读挂载到 `/docker-entrypoint-initdb.d`，PostgreSQL 初始化数据目录时按文件名顺序执行 `01-init-biz-schema.sql`、`02-init-agent-schema.sql`、`03-seed-demo-data.sql`。其中 `01` 已包含 V15、V16 和 V17。
- **已初始化的库**：`initdb.d` 不会再次执行，按版本号顺序执行本目录脚本补齐增量字段与索引。

## 脚本清单

| 文件 | 对应 init SQL 编号段 | 内容 |
| --- | --- | --- |
| [`V15__human_handoff_tickets.sql`](V15__human_handoff_tickets.sql) | `V15__human_handoff_tickets.sql` | 人工服务工单表、客服处理字段、状态约束重建、3 个索引 |
| [`V16__claim_review_and_agent_handoff.sql`](V16__claim_review_and_agent_handoff.sql) | `V16__claim_review_and_agent_handoff.sql` | `claims` 的 `thread_id` / `draft_id` / `review_note` / `reviewed_at`、幂等唯一索引与状态索引 |
| [`V17__insurance_plan_confirmations.sql`](V17__insurance_plan_confirmations.sql) | `V17__insurance_plan_confirmations.sql` | 方案确认回执表，使用 `(thread_id, draft_id)` 复合主键，删除方案时保留回执 |

## 执行方式

在仓库根目录，按版本号顺序执行：

```bash
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -f /dev/stdin < deploy/postgres/migrations/V15__human_handoff_tickets.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -f /dev/stdin < deploy/postgres/migrations/V16__claim_review_and_agent_handoff.sql
docker compose exec -T postgres psql -U "${DB_USER:-insurance}" -d "${DB_NAME:-insurance}" \
  -v ON_ERROR_STOP=1 -f /dev/stdin < deploy/postgres/migrations/V17__insurance_plan_confirmations.sql
```

若 PostgreSQL 直接运行在本机，使用 `psql` 客户端依次指定文件路径即可：

```bash
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -f deploy/postgres/migrations/V15__human_handoff_tickets.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -f deploy/postgres/migrations/V16__claim_review_and_agent_handoff.sql
psql "postgresql://${DB_USER}:${DB_PASSWORD}@localhost:${DB_PORT:-5432}/${DB_NAME}" \
  -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V17__insurance_plan_confirmations.sql
```

全部语句使用 `CREATE TABLE IF NOT EXISTS`、`ADD COLUMN IF NOT EXISTS`、`CREATE INDEX IF NOT EXISTS`、`DROP CONSTRAINT IF EXISTS`，可重复执行。V15 的状态约束新枚举是旧枚举的超集，重建不会与存量数据冲突。

已升级到 V16 的库只需在部署新版后端前执行 V17。升级时先暂停方案确认，等待旧进程完成在途请求，切换到新版后再恢复。旧版保存的方案没有记录来源草稿，V17 不会猜测关联或合并历史方案。若旧版在提交后发生过故障，重放相关检查点前需先核对业务记录。

## 设计选择

不引入 Alembic：迁移与首次初始化共用同一套 SQL 方言和幂等写法，与 compose 的 `initdb.d` 机制同构；执行不需要 Python 环境或额外依赖；脚本可重复执行且顺序由文件名确定。

## 边界

`01-init-biz-schema.sql` 中另有 `policies` 表引入时对 `claims` 的 `policy_id` / `claim_number` 增量语句及对应索引，位于 V16 编号段之前且无独立版本号，属于首次库结构的一部分，未单独析出。

首次初始化和增量迁移需保持一致。已删除方案的回执仍用于拦截旧草稿，恢复检查点时应一并保留相应的业务回执。
