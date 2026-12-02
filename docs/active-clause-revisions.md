# 活动条款版本：迁移、发布与来源核验

条款是否可检索、可复用或可用于保存方案，同时取决于 PostgreSQL 中产品的 `active_clause_revision_id` 和完整有效的 PDF 原文身份。保留在数据库中的旧父块、缺少新原文身份的 legacy 修订，以及尚未清理的旧向量，都不自动获得当前来源资格。

## 数据结构与升级顺序

V17 建立活动修订，V18 在其上新增 PDF 原文身份：

| 结构 | 用途 |
| --- | --- |
| `clause_revisions` | 每次导入的不可变快照：产品、文件名、`source_sha256`、`content_sha256`、预期父子块数量和创建时间；V18 增加 `provenance_version`、`extractor_version`、`page_count` |
| `products.active_clause_revision_id` | 当前已发布修订；允许为空，空值表示没有可用的活动条款 |
| `parent_chunks.revision_id` | 父块所属修订；迁移前历史块保留空值 |
| `parent_chunks` 原文身份 | V18 增加 `source_sha256`、从 1 开始的 `page_number`、`page_text_sha256`、`provenance_version` 和 `extractor_version`；新协议一个完整物理页对应一个父块 |

`clause_revisions` 的父子块数量必须大于零；新原文协议还要求 `parent_count = page_count`。产品活动指针和父块修订使用包含产品 ID 的复合外键，禁止指向另一产品的修订；新页号在同修订内唯一。表中有一条修订记录只说明它已准备，只有活动指针指向它才表示已发布；读取资格还要求修订和父块的文件哈希、协议、提取器和页范围相符，正文页哈希有效。

全新数据库按顺序执行 `deploy/postgres/init/01-init-biz-schema.sql`、`02-init-agent-schema.sql`，后者已包含 V17/V18 同等结构。已有数据库在原有业务与 Agent 表就绪后，依次执行 V17 和 V18；已完成 V17 的库只补 V18。工单 V15/V16 的既有升级要求仍按原说明处理。

在项目根目录，以有权升级目标应用数据库的账号执行以下命令；主机、用户和数据库名替换为部署环境实际值：

```powershell
psql -X -v ON_ERROR_STOP=1 -h <数据库主机> -U <升级账号> -d <应用数据库> -f deploy/postgres/migrations/V17__active_clause_revisions.sql
psql -X -v ON_ERROR_STOP=1 -h <数据库主机> -U <升级账号> -d <应用数据库> -f deploy/postgres/migrations/V18__pdf_original_provenance.sql
```

迁移以 `BEGIN` / `COMMIT` 包裹，可以重复执行；不回填历史修订或原文身份、不猜测页码、不删除历史父块，也不修改会话、已保存方案或工单。V18 保留已有活动指针。执行前应按部署流程备份并安排 DDL 升级窗口，随后部署匹配的后端代码。

从 V17 之前升级的产品没有已建立的活动修订，旧父块 `revision_id` 仍为空；从已完成 V17 的库补 V18 时，原指针可保持非空，但旧修订/父块的新增原文字段为空。两类 legacy 数据均被新读取规则排除，即使 Milvus 仍有向量也不能兜底。不要手工补造哈希、页码或原文协议来放行旧块。确认源 PDF 和配置后，从项目根目录进入 `agentService` 重新运行导入，以真实物理页原文、完整页清单和向量校验建立并发布新修订：

```powershell
Set-Location .\agentService
.\venv\Scripts\python.exe -B scripts/ingest_rag.py
```

脚本处理状态为 `active` 的产品。首次导入可由 API 启动后执行；查询端会刷新初次缺失的 Milvus schema 缓存，无需为了首次建库额外重启 API。代码升级本身仍需要重启现有进程。

## 单产品发布流程

1. 核对 PDF 路径并计算源字节哈希，由固定 `pypdf:7.0.1` 逐物理页提取原文并归档相同字节；不调用文档解析或整理模型。拒绝加密文档、任一空文本页或任何提取 warning。每页一父块、页内切子块；提取后与等待导入锁后再次核对源 PDF 未变化。
2. 取得现有 PostgreSQL 全局导入咨询锁，在锁内创建 Milvus 客户端；将新修订和新父块作为独立事务提交，保留所有历史父块。
3. 写入本次新子向量，核对写入返回数量，并以 Milvus `Strong` 一致性查询核对总数量及每个父块的子向量数量，避免总数相等却有父块缺失。正式发布前再次核对源 PDF 和归档哈希，向量生成期间文件变化或归档失效则拒绝发布。
4. 在短数据库事务中锁定产品，比较导入开始时看到的活动指针与当前值，检查产品、条款文件名、修订归属、原文身份与页哈希，确认物理页从 1 到 `page_count` 完整连续无重复且页清单摘要相符，再切换活动指针并提交。产品或原活动版本已经变化时拒绝覆盖，须重新读取产品后导入。
5. 发布提交后才尝试清理该产品的旧子向量；清理失败记录日志，新活动版本继续生效，不回滚到旧版。

PDF 提取、归档、原文身份、分块、父块事务或新向量准备失败都不会发布新活动版本，原活动指针保持不变。旧活动修订如果缺少新原文身份，失败后仍不可用，不能因此恢复 legacy 资格。新向量写入或校验失败时只尝试补偿清理本次 UUID 对应的向量；补偿失败仍保留全部父块及原有向量。首次导入失败则继续没有活动版本。

发布提交的回执失败可能无法判断事务是否已经成功，不能据此删除新向量或盲目回滚。先通过数据库读取活动指针及修订，再决定重试。一次运行中某个产品的发布前失败会中断后续处理，已经发布成功的其他产品不被撤销；发布后的旧向量清理失败只记日志，后续产品仍可处理。

## 四种检索模式使用同一当前性规则

`dense`、`bm25`、`hybrid` 和 `hybrid_rerank` 均先从 PostgreSQL 取得目标产品当前活动修订中原文身份有效的父块 ID，关闭该数据库会话，再向 Milvus 发送 `product_id` 与 `parent_id in [...]` 的共同过滤条件；产品 ID 须为严格正整数，父块范围来自数据库。没有合格活动父块时不访问 Milvus 或模型。旧向量、legacy 和准备中的新向量不能占用当前版本的候选预算。

四种模式均显式使用 `consistency_level="Strong"`，使独立查询客户端能读取刚发布且已完成校验的新向量。继续使用现有 collection、`dense` / `sparse`、`product_id` 与 `parent_id` 元数据；修订关系通过 PostgreSQL 父块关联，**无需给 Milvus 增加 `revision_id` 字段或重建 schema**。

向量检索完成后，再用新的短数据库会话按当前活动修订回查父块，同时限制产品、状态、条款文件名、PDF 文件哈希、协议/提取器和页范围，并校验原文页哈希。检索过程中如切换版本，本次可能减少结果或返回空，允许重新检索；不会用保留的旧父块兜底。数据库会话不会跨 Embedding、检索或重排网络请求持有。

## 缓存、旧确认卡和正式保存

来源快照包含 `chunk_id`、`revision_id`、产品、未经改写的完整物理页 `content`、文件 `source_sha256`、`page_number`、`page_text_sha256`、协议/提取器和覆盖这些内容/定位字段的 `content_hash`。缓存复用须重新读取当前活动修订并比较完整 canonical 快照，再按去重文件哈希验证原始 PDF 归档存在且字节一致。活动版本变化，即使新旧正文相同，旧修订来源也不能继续放行。

确认卡展示、确认恢复和正式保存都会重新核验当前来源与原始 PDF 归档。保存前的数据库核验与写方案在同一事务中执行，并持有产品共享锁至事务结束，避免通过核验后、保存前产品活动版本又被切换。缺少任一有效块/修订、PDF/页身份或归档的旧卡片、旧缓存和历史草稿会被拒绝，须重新研究、独立复核并生成新卡；历史记录不会被补造为已经验证的新版本。

来源核验失败时不会通过缓存或旧 `PASS` 自动恢复。需要重新检索、研究和复核；这不改变已经保存方案的历史内容。

## 运维查验与保证范围

可用只读查询检查当前指针、原文协议和导入计数。`NULL` 指针或缺少新原文协议的活动修订都需重新成功导入，不能手工跳过准备检查：

```sql
SELECT p.id, p.clause_name, p.active_clause_revision_id,
       r.provenance_version, r.extractor_version, r.page_count,
       r.source_sha256, r.content_sha256, r.parent_count, r.child_count
FROM products AS p
LEFT JOIN clause_revisions AS r
  ON r.id = p.active_clause_revision_id AND r.product_id = p.id
ORDER BY p.id;
```

修订与父块是历史快照，不在在线导入时删除。重复导入会增加 PostgreSQL 历史数据；旧向量清理失败也可能增加 Milvus 占用。若需回收，必须单独设计离线保留与在途引用策略；本改造不提供自动修订回收或自动回滚管理。

`source_sha256` 标识源 PDF 字节，`page_text_sha256` 标识未经改写的单页 `content` UTF-8 字节。对于 `pdf_text_v1`，`content_sha256` 标识按物理页号排序的 `(page_number, page_text_sha256)` 紧凑 JSON 清单；legacy 修订的该列保留原先整理稿摘要含义，不能混用。来源 `content_hash` 另覆盖产品、显示定位、正文和 PDF/页身份字段；修订/块编号独立核对。

归档默认位于 `agentService/data/cache/rag/source_pdf/<source_sha256>.pdf`，由 `GET /api/v1/clauses/<source_sha256>/pdf` 校验后提供。文件与物理页身份不保证表格语义、条款含义、推荐正确性、核保或报价；OCR 尚未覆盖，仍需核对原始版面、条件、否定和例外。详细契约和拒绝条件见 [PDF 原文溯源](pdf-original-provenance.md)。
