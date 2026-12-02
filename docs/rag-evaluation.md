# RAG 检索评测与证据复核

本目录说明如何把检索优化变成可复现实验，并记录一次已完成的四路对照结果。

## 实测结果（2026-12-02）

30 题、四路检索、同一环境与参数，120 次请求，0 错误 0 缺失。数据集从 10 份条款 PDF 各取 3 题，覆盖 26 个 category，`question_group` 不重复；每题校验 PDF SHA-256、物理页数与证据句在标注页内可定位（`issue_count=0`）。

| 模式 | hit@1 | hit@3 | hit@5 | MRR@5 | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| dense | 0.4667 | 0.8000 | 0.9000 | 0.6272 | 105.13 | 178.10 |
| bm25 | 0.7333 | 0.9667 | 1.0000 | 0.8472 | 60.69 | 121.49 |
| hybrid (RRF) | 0.6333 | 0.9667 | 0.9667 | 0.7722 | 69.04 | 218.17 |
| hybrid_rerank | **1.0000** | **1.0000** | **1.0000** | **1.0000** | 493.71 | 882.74 |

三条结论：

1. **BM25 优于稠密向量**：hit@1 0.7333 对 0.4667，hit@5 到 1.0000。条款问句里数字、期限、产品名和条款术语密集，稀疏精确匹配比 4096 维稠密向量更有效。
2. **RRF 融合稀释稀疏排序**：hybrid 的 hit@1 0.6333、MRR@5 0.7722 都低于 BM25，两路候选把 dense 的低位结果带入前排。
3. **模型重排提升排序质量，不提升召回上限**：hit@1 相对 BM25 +36.4%、相对 dense +114%，MRR@5 到 1.0000；hit@5 本已 1.0000。代价是 p50 从 60.69ms 升到 493.71ms（约 8.1 倍）。

工程决策：按 query 类型路由。数字、期限、条款号这类精确匹配题走 BM25（60ms，hit@5 100%），语义模糊题才启用混合检索加重排。

复现命令（`--dataset` 指向复核后的 30 题文件，`--out` 必须是新目录）：

```powershell
.\venv\Scripts\python.exe -B scripts/evaluate_rag.py run --dataset data/evaluation/insurance_rag.reviewed-30.jsonl --modes dense bm25 hybrid hybrid_rerank --k 5 --fetch-k 10 --timeout 60 --out output/evaluation/reviewed-30-01
```

30 题复核记录与 approved 数据集是本地评测产物，放在 `output/evaluation/`，不随仓库分发；从 `insurance_rag.seed.jsonl` 的 100 题候选集按「每份 PDF 3 题、question_group 不重复、category 优先覆盖、证据自足打分」可重建。

研究边界：本报告只测给定产品的条款检索命中与延迟，不评价生成回答正确率、引用蕴含、推荐合理性、拒答、多轮 Agent 任务或真实报价；`answer_accuracy`、`task_success_rate`、`token_cost` 保持 `null`。30 题由 AI 逐题语义复核，不是人工金标准；证据匹配是 NFKC + 去空白的文本覆盖代理，不理解同义改写。

## 交付内容

- `agentService/data/evaluation/insurance_rag.seed.jsonl`：从本地真实条款 PDF 构建的候选题，全部为 `pending`，不能直接称为人工金标准。
- `agentService/data/evaluation/sources.json`：来源文件、PDF SHA-256、物理页数、SQL 种子产品映射和抽取局限。两个产品可能共享同一文件，统计独立文档数时按来源去重。
- `agentService/scripts/evaluate_rag.py`：离线校验、真实检索对比和已有结果重算三个入口。
- `agentService/app/evaluation/`：不依赖模型框架的标签校验、指标和报告模块；真实服务入口隔离在 `live.py`。

PDF 页码是**包含封面、目录在内的物理页序，从 1 开始**。它是评测证据标注，并未给产品中的引用抽屉新增 PDF 页码功能。

## 1. 离线检查数据

以下 PowerShell 命令在项目后端目录执行，不连接模型、数据库或向量服务：

```powershell
Set-Location 'D:\xuan\insurance_project\hm-insurance\agentService'
.\venv\Scripts\python.exe -B scripts/evaluate_rag.py validate
.\venv\Scripts\python.exe -B scripts/evaluate_rag.py validate --check-sources
```

`--check-sources` 校验本地 PDF 内容哈希；`--verify-pdf` 可选核对证据所在的实际物理页。两者均为离线检查，不连接模型、数据库或向量服务。

已有可选 `pypdf` 环境可进一步核对证据所在的实际页文本：

```powershell
.\venv\Scripts\python.exe -B scripts/evaluate_rag.py validate --check-sources --verify-pdf
```

`pypdf` 仅用于这项可选离线审计，不是新增后端运行依赖；缺少时命令会明确报错。PDF 文本层的机器匹配不替代人工阅读，尤其是字体编码警告、金额、期限、否定词和例外条件。

## 2. 形成经过人工复核的评测集

逐题打开来源 PDF 的标注物理页，检查：问题能否由证据充分回答，是否遗漏前提/例外，金额单位和期限是否正确，产品 ID 与条款是否一致。证据应为完整语义片段；需要跨段回答时在 `evidence` 中添加多条，并保留各自的 `id` 和 `page`。

确认后，在记录中设置：

```json
{
  "review_status": "approved",
  "reviewer": "实际复核人",
  "reviewed_at": "YYYY-MM-DD"
}
```

上面的日期是格式说明，必须换成真实日期。脚本不自动批准，也不会代填复核人。建议将已核对的记录另存为 `insurance_rag.reviewed.jsonl`，保留原候选集和复核记录。`approved` 必须包含复核人及有效 ISO 日期。

先用少量开发题定位问题，再冻结未用于调参的测试题。按来源文档/问题组划分，同一条款的改写和共享文件的产品不能跨集合冒充独立样本。当前候选集没有被自动声明为独立测试集。

## 3. 真实服务检索对比

`run` 会读取项目已有配置，访问真实 PostgreSQL、Milvus、Embedding，以及所选模式使用的重排服务。调用可能产生供应商费用。执行前应完成知识库导入，确认 collection 已加载、dense/sparse 索引完整，并在评测期间暂停入库更新以固定语料。评测本身不会导入文档，也不会创建 collection/index 或加载 collection。

四种模式：

| 模式 | 查询路径 |
| --- | --- |
| `dense` | 查询向量化，单独搜索 dense 字段 |
| `bm25` | 中文 BM25 sparse 搜索，不调用查询 Embedding |
| `hybrid` | dense + sparse，RRF 融合（k=60） |
| `hybrid_rerank` | 复用现有生产混合检索与模型重排 |

当前固定 SDK 版本有输出字段过滤时原地修改共享向量字段列表的副作用，项目通过局部 `_FieldSafeMilvus` 兼容层避免该写入；默认与查询专用工厂均使用它。升级 SDK 后应重跑真实 SDK 加内存客户端的连续检索回归，再决定是否移除兼容层。正在运行的后端进程需重启以加载修改；本轮没有数据库 schema 或向量数据迁移。

各模式使用相同产品过滤、每路候选预算、子块返回上限和父块回查逻辑。混合模式有两路候选，因此不应将其描述成与单路完全相同的总计算预算。`--k` 是子块截止数量；去重后的父块可能少于 k。模式执行顺序按题循环轮换，以减少总是某一路先请求带来的偏差，仍建议独立重复多次并报告波动。

`--timeout` 是单次检索协程的超时。Embedding SDK 可能在线程中执行同步 HTTP；协程取消不能保证底层请求立即结束，因此它不是进程/网络硬时限，也不能保证超时后立即退出。需要供应商 HTTP 超时和独立进程限制时，应另外配置和验证。

先使用候选标签做 5 题连通性实验，结果会明确标记 `provisional`：

```powershell
.\venv\Scripts\python.exe -B scripts/evaluate_rag.py run --allow-pending --limit 5 --out output/evaluation/smoke-01
```

正式实验使用已复核并标记为 `approved` 的数据文件，默认拒绝存在 `pending` 的数据：

```powershell
.\venv\Scripts\python.exe -B scripts/evaluate_rag.py run --dataset data/evaluation/insurance_rag.reviewed.jsonl --k 5 --fetch-k 10 --timeout 60 --out output/evaluation/reviewed-01
```

输出目录必须是新目录，脚本不会覆盖旧实验。每次输出包含：

- `run.json`：数据集与评测/检索实现文件哈希、实际题目 ID、参数、运行状态、SDK/模型名称、原始结果。哈希用于辨认代码版本，不会自动归档源码；应配合 Git 提交或保留对应补丁。
- `records.jsonl`：每个已完成请求及时追加并刷新，异常退出后仍可保留部分结果。
- `report.json`：汇总、按问题类型分组、逐题匹配和错误。
- `report.md`：可阅读的对比表与指标限制。

程序只记录异常类型，不把供应商异常正文或连接参数写进报告。错误详情需要看本地服务日志。`run.json` 的本地 PDF 审计不证明当前数据库语料与 PDF 一一对应；运行元数据会保留 `corpus_version_verified: false`，直到项目真正具备语料版本校验。

## 4. 离线重算与中断恢复

```powershell
.\venv\Scripts\python.exe -B scripts/evaluate_rag.py score --dataset data/evaluation/insurance_rag.reviewed.jsonl --results output/evaluation/reviewed-01/run.json --out output/evaluation/reviewed-01-rescored
```

重算不会访问外部服务。数据集的原始文件 SHA-256 必须与原实验一致；即使只是重新标注或调整顺序，也应视作新版本，不允许静默套用旧结果。候选结果重算同样需要显式 `--allow-pending`。

原实验状态为 `running`、`failed` 或 `interrupted` 时，`score` 会读取同目录的 `records.jsonl`，缺失的题目/模式组合仍计入分母。若进程恰在写入时终止，仅最后一条未以换行结束、无法解析的 JSON 尾部（或末尾半个 UTF-8 字符）可被舍弃，以恢复已完成的前序记录；合法但没有换行的 JSON 仍会纳入。重算报告在 `provenance.discarded_tail_bytes` 与 `provenance.journal_recovery` 中记录恢复情况，且不改写原始实验文件。完整坏行、中间坏行及重复组合继续报错。脚本没有自动恢复服务调用或重复请求，以免造成不可追踪的混合实验。

## 指标口径

| 指标 | 定义 |
| --- | --- |
| Hit@k | 前 k 个去重父块是否覆盖至少一条标注证据，再对题目取均值 |
| evidence Recall@k | 每题已覆盖的标注证据数 / 该题证据总数，再对题目取均值 |
| MRR@k | 首个覆盖证据的父块排名倒数；没有命中则为 0 |
| p50 / p95 | 查询向量化、检索/重排和父块回查总耗时的线性插值分位数，不含客户端初始化 |
| error / missing | 请求错误数 / 没有结果记录的组合数，两者都计入质量指标分母 |
| scope violations | 返回父块的产品 ID 或条款名与题目不一致的数量；不计为命中 |

证据匹配只做 Unicode NFKC 和空白归一化，保留标点，避免把 `1.5` 与 `15` 混同。它是可复现的文本覆盖代理，不理解同义改写，也不保证引用蕴含或答案完整。父块很大时可能更容易命中，比较切块方案时还应补充上下文长度和噪声分析。

当前没有穷尽全部相关条款，故不把未标注内容一律当负例，也不输出容易误导的 Precision/nDCG。`answer_accuracy`、`task_success_rate`、`token_cost` 保持 `null`。不得把本报告的检索命中率写成回答准确率。

命令退出码：0 表示校验/运行正常，1 表示来源不匹配或报告存在错误/缺失/越界召回，2 表示参数、格式或初始化失败，130 表示用户中断。质量指标低但请求成功不会自动失败，项目尚未虚构验收阈值。

## 下一层真实联调记录

在检索实验之后，另行记录以下实际交互；本轮没有把它们伪装成已完成的评测：

1. 条款问题得到回答，引用内容足以支持关键结论。
2. 多轮补充需求后生成方案，确认前无业务落库，确认后出现方案。
3. 修改需求产生新草稿，旧卡片确认被拒绝。
4. 断开 SSE、刷新和切换会话后，服务端历史与卡片状态一致。
5. 数据库或模型超时有可恢复的错误表现。
6. 两个独立用户/会话并发时，分别核对消息、引用和方案的归属。

鉴权、保存与 checkpoint 的跨故障幂等、知识库原子版本切换仍是独立工程任务，本轮评测模块不代表它们已经完成。
