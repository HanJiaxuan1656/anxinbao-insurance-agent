# Agent 工作流离线评测

项目除条款检索基准外，还提供一组可重复执行的 Agent 工作流回归。它复用真实 LangGraph、工具、确认节点、客服接口和内存数据库测试，模型、数据库、检索等外部依赖由固定测试替身隔离；运行不会访问百炼、真实数据库、Milvus 或网络。

## 运行

在 PowerShell 中执行：

```powershell
Set-Location 'D:\xuan\insurance_project\hm-insurance\agentService'
.\venv\Scripts\python.exe -B scripts/evaluate_agent.py validate
.\venv\Scripts\python.exe -B scripts/evaluate_agent.py run --out output/evaluation/agent-workflows-$(Get-Date -Format yyyyMMdd-HHmmss)
```

`validate` 只检查场景定义和测试用例能否解析。`run` 会执行离线回归；输出路径必须是新的目录，不覆盖已有结果。每次运行生成：

- `run.json`：数据集 SHA-256、场景结果、运行状态和是否访问外部服务。
- `report.json`：机器可读的汇总和逐场景/逐测试结果。
- `report.md`：便于阅读和面试演示的报告。

如果需要独立重算已完成的报告：

```powershell
.\venv\Scripts\python.exe -B scripts/evaluate_agent.py score `
  --results output/evaluation/agent-workflows-<run-id>/run.json `
  --out output/evaluation/agent-workflows-<run-id>-rescored
```

重算会核对数据集哈希，并且同样要求新输出目录。

## 当前场景

用例清单位于 `agentService/data/evaluation/agent_workflows.seed.json`：

- 多智能体研究与独立复核，检查确认前不保存、拒绝后草稿版本更新、来源引用保留和确认后只保存一次；
- 旧版本确认和重复提交保护；
- 转人工问题/电话信息收集、确认中断和预览脱敏；
- 工单确认、联系结果记录和重放保护；
- 未接通、仍需跟进、撤回、解决、转客服代表的状态流转；
- 用户工单归属和客服令牌校验。

新增场景时先在 `agentService/tests/` 写出可重复的自动化测试，再将其完整 unittest ID 添加到清单。`checks` 用于报告分类，不替代测试断言；真正的验收逻辑仍在对应测试中。

## 指标与边界

- **场景通过率**：一个场景关联的测试全部通过才算通过；错误和缺少结果都不会算作通过。
- **测试通过率**：所有已运行的独立测试中的通过比例。
- **引用场景 / 副作用边界通过率**：按清单标签汇总相应场景；具体断言包括来源是否保留、确认前是否写库、确认后是否重复保存，以及无权限请求是否被拒绝。
- **p50 / p95**：当前机器运行单个场景的耗时，供同一环境的本地回归参考。它不是线上延迟。

2026-12-02 的基线在本机环境中为 **6/6 场景、10/10 测试通过**。该结果只说明固定测试行为下的工作流和边界断言通过；它**不证明真实模型回答准确率、生产任务成功率或 token 成本**。条款事实与引用质量的固定证据回答评测见 answer-evaluation.md；RAG 检索对比见 [`rag-evaluation.md`](rag-evaluation.md)。
