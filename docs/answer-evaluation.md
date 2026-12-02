# 固定证据回答质量评测

这个评测用 10 道保险条款问题和人工确认的 PDF 原文，直接测试 `EVALUATION_PROVIDER` 指定通道生成的回答及引用（默认 Ollama，可切百炼）。它把证据固定提供给模型，因此可以观察生成质量，但不测 RAG 检索，也不代表完整 Agent 的任务成功率。

## 先审核问题和证据

候选集位于 agentService/data/evaluation/insurance_answer.seed.jsonl，人工核对材料位于 agentService/data/evaluation/insurance_answer.review.md。10 道题分别来自 10 份 PDF，当前全部是 pending。机器页码和哈希校验仅证明证据文字来自指定 PDF 的对应物理页，不能确认题意、证据充分性、法律含义或遗漏条件。

先离线检查数据集、PDF SHA-256 和证据物理页：

    Set-Location 'D:\xuan\insurance_project\hm-insurance\agentService'
    .\venv\Scripts\python.exe -B scripts/evaluate_answer.py validate --check-sources --verify-pdf

打开审核材料并逐题对照 PDF。确认问题、证据段和待审核事实/条件准确完整后，才在对应 JSONL 题目中填写真实审核人、审核日期（YYYY-MM-DD）并把 review_status 改为 approved。不确定的题保留 pending；修改证据时也要重新检查 PDF 物理页。只有明确标记为 approved 且具备复核记录的题可进入生成运行。

## 运行生成

每次最多 3 题，按串行方式逐题发送一次请求；SDK 自动重试设为 0。可以显式选择已批准题目：

    $runId = Get-Date -Format 'yyyyMMdd-HHmmss'
    .\venv\Scripts\python.exe -B scripts/evaluate_answer.py run --case-ids answer-eval-001 answer-eval-002 answer-eval-003 --out "output/evaluation/answers-$runId"

也可以省略 case-ids，使用数据集最前面的 3 题。未审核题、来源 PDF 哈希不符或证据物理页不符时，程序会在模型初始化和输出目录创建前停止。运行使用现有 .env 中 `EVALUATION_PROVIDER` 指定的通道配置，不会改写配置文件。输出目录必须是新的路径。

run.json 保留问题与数据哈希、提示词版本和哈希、模型名、逐题原始回答、解析后的引用、结构检查结果、耗时和供应商返回的 token 用量。供应商未返回用量时记为 null；当前不计算费用。错误只记录异常类型，不保存可能包含端点或响应正文的错误信息。

## 人工评分与重算

先生成与本次运行绑定的复核文件：

    .\venv\Scripts\python.exe -B scripts/evaluate_answer.py review-template --results "output/evaluation/answers-$runId/run.json" --out "output/evaluation/answers-$runId-review"

对照 review-instructions.md 和 PDF，编辑新目录下 reviews.json。为每题人工填写三个 0–2 分字段：

- grounding：回答事实是否由条款证据支持。
- citation：引用是否准确，并覆盖关键主张。
- conditions：重要前提、限制、例外和终止条件是否完整。

未复核的分数保留 null。填写任一分数时，必须一并填写实际复核人的姓名和 YYYY-MM-DD 日期；程序不会代填。三项全部为 2 才算完全正确。之后生成报告：

    .\venv\Scripts\python.exe -B scripts/evaluate_answer.py score --results "output/evaluation/answers-$runId/run.json" --reviews "output/evaluation/answers-$runId-review/reviews.json" --out "output/evaluation/answers-$runId-scored"

评分程序会校验数据集哈希、运行文件哈希和题目 ID，拒绝部分运行、重复题目、无效评分及已有输出目录。报告同时给出复核覆盖率、完整评分子集正确率，以及将未评分题按未通过计入全样本分母的严格正确率。引用自动检查只验证证据 ID 和引用文字是否对应，不能证明回答语义正确或覆盖了所有条款要点。

## 和其他评测的区别

- evaluate_agent.py 是离线确定性工作流回归，模型由测试替身隔离。
- evaluate_rag.py 测真实检索对候选证据的命中，不评回答正确率。
- 本评测在固定证据输入下调用 `EVALUATION_PROVIDER` 指定的生成通道，只评价回答生成和引用，并要求人工逐题评分。
- 真实检索加完整 Agent 的线上端到端成功率仍不在本轮指标范围内。
