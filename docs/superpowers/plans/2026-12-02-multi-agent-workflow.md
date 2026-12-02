# 三 Agent 推荐流程实施计划与完成记录

**日期：** 2026-12-02  
**状态：** 当前工作树实现已落盘；离线验收已执行，真实服务联调与质量对照待做。

**目标：** 将保险推荐拆为真实的方案顾问、只读产品研究员、只读独立复核员，使用明确任务和类型化交接，经过确定性校验及版本绑定后才向用户展示可确认草稿。

**架构：** 保留现有父图、checkpoint、SSE 和人工确认。顾问负责沟通、规划及调用协作工具；研究员和复核员每次从显式任务开始，checkpointer=False，只拥有候选产品/条款读取工具。所有新增方案保存继续由父图用户确认节点执行。

**技术：** LangChain create_agent / ToolStrategy、LangGraph、Pydantic、FastAPI SSE、现有 SQLAlchemy 服务、React、Ant Design、unittest、Node test runner。

## 实施约束

- 不覆盖既有工作区修改，不修改现有本地 .env。
- 模型输入裁剪不删除完整父图 checkpoint；专员不默认接收顾问全部工具历史。
- 研究和复核都只读；顾问既有的显式删除权限与新增方案确认保存分开描述。
- 不输出隐藏推理，不把额外模型角色数当作质量提升证据。
- 预算分配不能表述为真实报价或核保结论。

## Task 1：类型化任务、证据与复核契约

**文件：** agentService/app/agents/contracts.py、collaboration.py；agentService/tests/test_collaboration.py。

- [x] 定义 ResearchRequest、UserCase、ResearchResult、EvidenceBundle、PlanProposal、ReviewReport 等严格契约。
- [x] 用原始用户事实/画像生成 case_version，代码生成 evidence_version。
- [x] 仅从成功且匹配调用的真实工具结果收集产品/原文，拒绝伪造产品、来源及跨产品引用。
- [x] 校验 PASS 无未解决问题，缺少用户事实必须走 NEED_USER。
- [x] 增加契约与引用负面测试。

## Task 2：真实只读研究员和复核员

**文件：** agentService/app/agents/specialists.py；agentService/tests/test_specialist_agents.py。

- [x] 分别创建 product_researcher 和 plan_reviewer，使用独立提示和 ResearchResult / ReviewReport 结构化返回。
- [x] 仅绑定 query_candidate_products、query_product_clause；不授予保存、删除、确认或工单权限。
- [x] 使用显式任务，checkpointer=False，内部执行附 insurance_internal 标记。
- [x] 将系统提示、读取工具和结构化输出 schema 都计入输入估算；必要上下文超限时明确失败。
- [x] 每次专员运行限制 12 次工具调用；内部 recursion_limit=64，覆盖中间件和结构化输出的额外图步骤。
- [x] 以真实 LangGraph 和假模型测试任务隔离、只读工具、输出格式与调用上限。

## Task 3：顾问委派、定向返修和版本放行

**文件：** agentService/app/agents/collaboration_tools.py、insurance_advisor.py、orchestrator.py、schemas.py。

- [x] 顾问以 research_products 研究，以 submit_plan_proposal 提交规划，不直接绑定旧草稿保存入口。
- [x] 一次只允许一个协作工具调用，避免并行更新同一协作状态。
- [x] 方案先校验版本、产品和引用，再用现有业务服务规范化草稿，随后交独立复核。
- [x] RETURN 按 research/planner 定向修复；NEED_USER 同轮停止并追问。
- [x] 研究最多 3 次；提交/复核尝试最多 3 次，含首版和最多两次返修，确定性校验失败也消耗提交次数。
- [x] 新需求或拒绝反馈开启新协作周期，不能复用旧通过结论；既有 MAX_REJECT_RETRY=2 仅用于拒绝后顾问只说不做的父图补推。
- [x] 复核通过后由代码生成新草稿 ID 和 review_approval，绑定方案、证据与提案指纹；确认展示和实际保存前再次验证。
- [x] 保留用户最终 approve/discard/reject 语义，旧版本失效不能写库。

## Task 4：真实阶段提示和历史恢复

**文件：** agentService/app/modules/chat/service.py、chat_thread/service.py；frontend/src/types.ts、additionalInfo.ts、WorkflowStagePanel.tsx、AdvisorPage.tsx、styles.css；前端对应测试。

- [x] 过滤内部专员模型消息及内部重试，不作为公开答案或历史气泡展示。
- [x] 发送 workflow_stage 的 research/planning/review/revision/awaiting_confirmation/needs_info/stopped 阶段，按真实执行分支更新。
- [x] 流中合并多次事件为持久化 workflow_stages，保留来源、方案产品和人工工单信息。
- [x] 前端使用默认折叠记录，只展示 stage/status/message；阶段事件不误识别为条款来源。
- [x] 保留无正文但有阶段信息的助手消息，避免确认中断时丢失进度。
- [x] 等待用户确认不能表述为用户已确认完成。
- [x] 验证中文分片 SSE、历史恢复、事件合并、公开字段和面板渲染。

## Task 5：离线验收与文档

- [x] 最终后端全套离线回归：279/279 通过；覆盖真实三套 Agent 图与 ChatService 的组合、拒绝后重做、确认身份、引用和阶段恢复、重复确认拦截。
- [x] 真实人工服务最小图的批准、取消分支通过，确认入口写入附加信息不会破坏动态中断。
- [x] 顺序读取 8 份产品条款仍能完成结构化产物；工具读取硬限保持 12 次。
- [x] 前端阶段任务执行 npm test、npm run lint、npm run build，通过；当时工作树前端测试合计 37 项。
- [x] 使用现有本地前端、mock API/SSE 做桌面和移动端检查，覆盖真实增量阶段、折叠交互、确认时保留阶段记录、产品信息和历史刷新。
- [x] 新建 docs/multi-agent-workflow.md 说明架构、角色权限、上下文、循环上限、启动和限制。
- [x] 最终差异检查通过；原有工作区修改保留。

从项目根目录重跑；测试数量会随工作树变更，以下命令输出才是当次验收结果：

~~~powershell
Set-Location .\agentService
.\venv\Scripts\python.exe -X utf8 -B -m unittest tests.test_collaboration tests.test_specialist_agents -v
.\venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -q
Set-Location ..\frontend
npm test
npm run lint
npm run build
~~~

本记录不宣称已完成真实提供商集成。离线模型、数据库和检索均由假模型或替代对象隔离；前端浏览器验证也不连接真实后端。

## 后续验收（未完成）

- [ ] 用本地真实配置联调模型、PostgreSQL/checkpoint、产品库和 Milvus，核实新流程完整走通。
- [ ] 验证真实提供商的 ToolStrategy 输出、长证据预算和工具调用上限表现。
- [ ] 实际执行用户确认保存、拒绝返修、过期确认、刷新恢复和异常中止。
- [ ] 用固定业务样本对比旧流程与新流程的事实正确率、需求遵循、延迟和调用成本，未做之前不承诺质量提高。

上述待办是后续真实验收范围，不应通过把测试替身的成功解释为真实业务成功来勾选。
