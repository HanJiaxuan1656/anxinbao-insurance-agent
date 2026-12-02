# 保险推荐的三 Agent 协作流程

本文对应 2026-12-02 的工作树实现。推荐路径由三个真实的模型 Agent 协作：方案顾问负责规划与用户沟通，产品研究员读取产品与条款，独立复核员检查证据和方案。意图路由、闲聊、人工服务等既有分支仍然存在；“三个 Agent”不是项目全部节点的数量。

当前路径已集成用户事实台账、逐条主张复核，以及经数据库和归档重校验的 PDF 物理页原文来源复用。默认导入直接使用固定提取器的原始页文本，不再把 LLM 整理稿当作权威父块。这些约束用于防止事实、引用和版本错配；角色分离和多次模型判断仍不保证回答正确，也不代表已经通过对照实验证明质量提高。

## 角色和权限

| 角色 | 输入和产物 | 业务工具权限 |
| --- | --- | --- |
| 方案顾问 / 规划者 | 用户对话与画像；提交 ResearchRequest 和 PlanProposal；统一解释结果、追问未知事实 | research_products、submit_plan_proposal、查询画像、查询已存方案；沿用用户明确要求下删除既有方案的工具 |
| 产品研究员 product_researcher | 显式 UserCase 和上次 repair_report；返回 ResearchResult，代码汇总成 EvidenceBundle | 仅 query_candidate_products、query_product_clause，只读 |
| 方案复核员 plan_reviewer | 显式 UserCase、EvidenceBundle、PlanProposal；返回 ReviewReport | 同样只有候选产品、条款的只读查询工具，可补查以核对问题 |

顾问不再直接绑定查询候选、查询条款或 save_insurance_plan 来绕过协作。submit_plan_proposal 只可能生成草稿；新增方案的正式保存仍在父图确认节点内完成。研究员和复核员都不能保存、删除、替用户确认或创建人工工单。

三个角色各有独立通道：方案顾问 `ADVISOR_PROVIDER`、产品研究员 `RESEARCHER_PROVIDER`、独立复核员 `REVIEWER_PROVIDER`；转人工收集另有 `HANDOFF_PROVIDER`。四者可分别指定 `ollama` / `dashscope`，没有全局开关。它们是独立调用、提示词、权限和任务上下文，不意味着一定使用不同模型厂商。

## 任务和数据如何流转

~~~mermaid
flowchart TD
    U[用户需求] --> A[方案顾问：沟通和规划]
    A -->|ResearchRequest + UserCase| R[只读产品研究员]
    R --> T[候选产品与条款查询]
    T --> E[代码校验并生成 EvidenceBundle]
    E --> A
    A -->|PlanProposal| V[确定性产品、金额、版本与引用校验]
    V --> C[只读独立复核员]
    C -->|RETURN：research| R
    C -->|RETURN：planner| A
    C -->|NEED_USER| U
    C -->|PASS| S[代码生成草稿与版本封印]
    S --> H[父图：用户确认]
    H -->|approve 且再次校验通过| DB[保存方案]
    H -->|reject：新需求、新研究| A
~~~

一次研究和一次方案提交必须分开调用；同一条模型消息并行调用多个协作工具会被拒绝，避免它们竞争更新同一份协作状态。

契约定义在 [contracts.py](../agentService/app/agents/contracts.py)，均由 Pydantic 校验，未声明字段不被接收：

- ResearchRequest：实际需求、用途 recommendation/question、险种、指定产品和待查问题；insured_subject_id 指定本次被保险人，fact_updates 提交带用户原话的事实更新，reuse_verified_sources 显式请求复用指定 product_ids 的已核验来源。
- UserCase：原始用户说明、公开对话、最近成功画像结果、之前轮次的有序候选快照、本次研究任务和补充事实台账 facts。候选快照用于独立核对“第二款”等指代，不直接恢复旧条款。内部重试和非反馈确认控制消息不作为新的用户事实。
- ResearchResult：ready、needs_info 或 evidence_gap，以及 findings、限制和追问。每条 finding 有产品、主张类型、陈述、来源和连续逐字引文；claim_id 由服务端校验并生成。
- EvidenceBundle：case_version、独立 evidence_version、实际候选、原文来源和结构化研究结果。
- PlanProposal：用户/证据版本、方案、逐产品 evidence_refs、取舍及未解决问题。每组 evidence_refs 同时列出具体 claim_ids 和对应 source_ids。
- ReviewReport：PASS、RETURN 或 NEED_USER，以及逐条 claim_checks；问题必须给出 code、location、message 和 research/planner/user 修复目标。PASS 不允许仍有 issues，也不能缺少所选主张的支持检查。

EvidenceBundle 不是照抄模型 summary。代码从成功且匹配 tool_call_id 的真实工具结果收集产品和条款，检查产品 ID、来源 ID、产品归属和完整原文身份；只有服务器从当前数据库重载并通过 PDF 归档字节哈希检查的缓存来源可以补入当前任务。推荐研究仍须在本次研究中实际查询候选产品，取得可定位的条款证据。

纯产品条款问答使用 research_products(purpose=question)，由顾问按本版已核验来源回答；它不能直接拿来生成方案确认卡，也不要求为了问答强行生成一份方案。

## 用户事实按被保险人保存

每个会话的 case_facts 保存补充事实台账，UserCase.facts 携带本次视图。记录包含 subject_id、subject_label、事实字段、值、source_quote、真实用户消息列表中从 0 开始的 source_turn，以及服务端生成的 fact_id 和状态。当前字段为被保险人、年龄、年缴预算、预算范围（budget_scope）、健康说明、职业和保障需求；不是把助手回复、工具结果或研究摘要当作用户事实。

更新必须能逐字定位到真实用户原话，并能对应到该被保险人。已有对象的相同标签及已识别角色别名必须沿用原 subject_id；不能把“妈妈”改成新编号来绕过旧记录和纠正历史，也不会猜测合并身份。多人说明应引用只涉及目标对象的片段；已经涉及多位被保险人时，“预算改为 2000”这类未指明对象的跟进需要先澄清。数字同时检查原话中的完整数值、千/万单位和上下文，不能把年龄、月预算或截取出来的数字当成年缴预算。health_notes 的值与引文必须保留完整健康陈述，不能从“妈妈没有确诊糖尿病”中只截出“糖尿病”，也不能靠推断补齐诊断。

祖辈角色（奶奶、外婆、姥姥、爷爷、外公、姥爷）纳入角色别名；「我奶奶」按投保人所有格解析，不判成投保人本人。承接上文的省略主语事实（例如「79，年预算3000内……」）只有在本轮 ResearchRequest 显式指定该被保险人、且引文与整条用户消息都没有提到其他人物时才放行；其他情况仍要求带称呼的原话。同一轮里出现年龄与预算两个数字时，数值接地只判断引文范围内的数字，同时保留月缴、年龄等语境词检查。

confirmed=false 的事实保留为 uncertain，不会因重复提交变成已确认。同一对象同一字段出现不同的有效值时保留 conflict，只有真实用户在更新轮次明确修正、并用 supersedes 指向旧 fact_id，才能把对应旧记录标为 superseded；历史记录保留，重复提交幂等。顾问不能替用户消除含糊冲突。

推荐必须明确 insured_subject_id，该对象必须有可核实记录，并且有已确认、无冲突的年缴预算。对象或预算缺失、预算仍不确定或该对象存在事实冲突时，协作返回 needs_info / NEED_USER，先补充确认信息。已确认预算下，每个方案产品都要填写预算分配参考，合计不能超过上限；方案中填写的对象和已确认年龄也须一致。条款问答不强制要求提供年缴预算。

如果后续真实用户原话出现尚未处理的明确数字预算，不能因 fact_updates 为空就静默沿用旧上限。pending_budget_turns 仅识别“预算 / 預算 / budget”与阿拉伯数字这类清楚线索，不提取新金额或写入事实；明确属于另一人的说明跳过，含糊或多人说明仍待处理。研究工具以 RETURN / planner 要求顾问先依据现有原话补齐台账，不必让用户重复已经说清的信息；确有不确定或冲突时再向用户澄清。之后一条有来源的明确预算重申可以覆盖更早的待处理说明。

case_facts 在新研究、用户拒绝返修和协作重置时保留。它没有替代、摘要或截断原始用户历史；原话仍用于来源校验和专员任务。事实解析与输入预算的关系见 [模型上下文预算](model-context.md)。

## 主张、逐条复核和原文来源

每条 finding 用 quotes 关联 source_id 与该来源 `content` 中的连续逐字原文。每个权威来源是完整单物理页，具有文件 `source_sha256`、从 1 开始的 `page_number`、`page_text_sha256`，以及 `pdf_text_v1` / `pypdf:7.0.1` 协议和提取器身份；原样保留空白、标点、数字及脚注，不做 NFKC 或 LLM 改写。模型整理稿、summary、`retrieval_text` 或缺少身份的历史内容不能代替引文，也不能使研究进入 `ready`。服务端校验产品归属、来源集合、原文身份和逐字引文，并以产品、类型、陈述、来源和引文确定 claim_id。提案逐产品关联具体 claim_ids，其 source_ids 必须恰好等于这些主张的来源并集；只有产品编号和一个泛泛引用不能代替主张关联。

复核员对提案所选主张逐条返回 supported、unsupported 或 needs_info，并列出实际来源和核验说明。只有所选主张全部且恰好被检查、每条均为 supported、且没有遗留 issues，代码才接受 PASS；supported 引用必须通过相同原文身份守卫，不能追加未经验证的来源放行。引用和引文匹配只能证明定位与一致性，不能自动证明陈述在语义上被原文充分蕴含；复核员仍须检查条件、否定、例外与推荐理由中未关联的产品事实。

复核员实际调用条款工具取得的来源会经同样的工具配对、产品及原文身份检查后并入 EvidenceBundle；新增来源产生新的 evidence_version，提案同步使用该版本。同一来源编号按完整 canonical 快照比较，不能覆盖不同文件、页位、修订或原文，即使文字相同也不能混用；问题和逐条检查也不能引用未实际取得的来源。需要进一步研究或重写主张时，仍按 repair_target 返修。

## 有限来源缓存与重新核验

会话 source_cache 最多保留 40 个最近更新的有效来源快照，保存真实 chunk_id、revision_id、产品、条款定位、原始物理页正文、PDF/页身份及 content_hash。它是补充缓存，不是复用授权，也不把专员旧工具轨迹全部回放。content_hash 覆盖产品、条款名称、显示定位、未经改写的正文、source_sha256、page_number、page_text_sha256、provenance_version 和 extractor_version；它不是整套语料库或全局索引版本，修订与块编号另行核对。

只有 ResearchRequest 显式设置 reuse_verified_sources=true 并列出仍考虑的 product_ids，服务器才尝试从当前数据库重新读取这些块，比较完整 canonical 快照，并按去重文件哈希核对原始 PDF 归档字节。通过后可以沿用原 source_id；来源被删除、活动修订切换、原文或页位变化、缺少有效身份、归档缺失/篡改或重载失败时，不能用缓存放行，研究员需要重新检索。保留的旧父块、legacy 和 prepare 阶段父块不能作为当前来源。复用仍要求本次查询候选产品、生成当前任务的证据版本、重新规划并独立复核，不能复用旧 PASS 或旧确认草稿。

确认卡展示前、确认节点恢复重放时及正式保存前，父图会重新读取全部证据块并核对原始 PDF 归档，检查完整来源身份与当前活动修订一致，不受 40 条缓存上限限制。缺少任一有效块/修订、PDF/页身份或归档的旧来源和旧卡片均拒绝放行，须重新研究和复核；正式保存时数据库产品锁与方案写入位于同一事务。历史引用保留展示不代表可以继续批准旧证据。迁移、四模式检索与失败恢复见 [活动条款版本说明](active-clause-revisions.md)，字段和物理页定义见 [PDF 原文溯源](pdf-original-provenance.md)。文件和页身份不保证表格语义、推荐正确性、核保或个性化报价。

## 版本封印和有限返修

通过确定性校验和逐条独立复核后，代码才生成新的 _draft_id 与 review_approval。封印绑定用户版本、证据版本、proposal_version、草稿 ID，以及 UserCase、规范化方案、证据包、提案和复核报告的 SHA-256 指纹。展示确认卡前与恢复确认时会检查封印及当前数据库来源；用户批准后、正式保存前还会再次检查复核状态和产品有效性。只把 ReviewReport 改成 PASS 不能沿用原封印。

用户新要求、证据、提案、复核报告或展示草稿发生变化，旧复核结果不能直接放行新版本。用户拒绝并给出修改方向后清空本轮协作产物，保留事实台账和有限来源缓存，再重新研究、规划和复核；旧确认标签页不能批准另一版本，已消费的确认也不能再次保存。

这是服务端状态一致性检查，不是带密钥的数字签名，也不替代用户身份校验和数据库权限。

当前源码上限如下，修改代码后应同步本文：

| 约束 | 当前值 | 作用范围 |
| --- | --- | --- |
| MAX_RESEARCH_ATTEMPTS | 3 | 一个协作需求周期最多执行三次研究 |
| MAX_REVIEW_ATTEMPTS | 3 | 首次方案提交加最多两次返修；确定性校验失败也消耗提交次数，不是保证有三次实际模型复核 |
| MAX_SPECIALIST_TOOL_CALLS | 12 | 每次研究员或复核员运行的工具调用限制 |
| 内部 recursion_limit | 64 | 为中间件步骤预留空间；实际读取仍受 12 次工具调用硬限约束 |
| MAX_REJECT_RETRY | 2 | 既有父图在用户拒绝后、顾问只说不做时的补推次数；与独立复核计数不同 |
| case_facts.records | 200 | 每会话事实历史总数，包括 superseded 记录 |
| ResearchRequest.fact_updates | 24 | 每批事实更新数 |
| source_cache | 40 | 每会话可候选复用的来源快照；复用仍须数据库核验 |

RETURN 的 research 目标必须先补证再重交；planner 目标允许在当前证据下修改组合、预算分配或说明。NEED_USER 阻止同轮继续协作，先向用户追问；达到上限则停止并解释未解决问题或建议人工协助。新用户输入会开启新的协作周期，因此这些数字不是整个聊天会话的全局调用或费用上限。

实现位置：[collaboration.py](../agentService/app/agents/collaboration.py)、[collaboration_tools.py](../agentService/app/agents/collaboration_tools.py)、[specialists.py](../agentService/app/agents/specialists.py)、[orchestrator.py](../agentService/app/agents/orchestrator.py)。

## 历史持久化不等于每个模型看全部历史

父图和方案顾问仍使用 checkpoint 保存会话及协作产物，包括每会话事实台账和来源缓存；模型输入预算只作用于临时视图，不为缩短输入而删除父图已有历史、消息 ID、引用或待确认草稿。顾问额外看到带来源事实的数据视图，该视图不具有新增指令权限，也计入输入预算。

研究员、复核员使用 checkpointer=False。每次由协作工具传入一个明确任务，从新任务开始，不恢复之前专员的工具轨迹，也不把顾问的整个工具 transcript 原样传入。UserCase 当前仍包含公开用户/助手对话，并非只有一句摘要；研究员和复核员还会看到自己本次运行产生的工具调用及结果。代码显式传回的结构化产物进入父图状态，不代表专员内部所有模型消息都会自动永久保存到父图。

顾问的模型输入策略沿用 [模型上下文预算](model-context.md)。专员不通过截断当前任务/证据来强行满足预算；系统提示、只读工具及结构化输出 schema 一并估算，超过 ADVISOR_CONTEXT_TOKENS 时明确失败。CONTEXT_CHARS_PER_TOKEN 是近似估值，应为模型输出和提供商差异留余量。

## 前端显示什么

后端只发送公开阶段事件，不发送隐藏推理。additional_info 流可以多次包含：

~~~json
{
  "workflow_stage": {
    "stage": "review",
    "status": "running",
    "message": "独立复核员正在核对原始需求、条款与方案。"
  }
}
~~~

stage 可为 research、planning、review、revision、awaiting_confirmation、needs_info、stopped；status 可为 running、completed、blocked。ChatService 把发生过的阶段汇总为 workflow_stages 数组，与来源、plan_items、人工工单一同关联到本轮最终公开 AI 消息，供历史接口恢复。

前端默认只显示最新阶段的简短信息，用户可展开记录。阶段消息不会被当成条款来源，多个 SSE 更新不会覆盖已有引用/产品/工单；没有正文但有阶段信息的响应也不会因确认卡出现而被清理。等待确认仅表示草稿已就绪，不能显示成用户已确认。专员运行带 insurance_internal 标签，公开 token 流据此过滤；历史接口过滤 context_internal 控制消息，也不把专员原始工具轨迹作为用户对话展示。

新原文来源在引用列表和抽屉显示 PDF 物理页号，正文使用纯文本保留空白及字符，并提供 `/api/v1/clauses/<source_sha256>/pdf#page=<page_number>` 链接。物理页包含封面和目录，可能与印刷页脚不同。旧引用缺少新身份时明确显示“尚未核验 PDF 原文与页码，仅供历史查看”，这只是历史兼容，不能支持新的推荐。

## 离线验证与启动

在项目根目录执行以下命令。已有本地 venv 和前端依赖时，无需为本次改造新增测试依赖：

~~~powershell
Set-Location .\agentService
.\venv\Scripts\python.exe -X utf8 -B -m unittest tests.test_case_facts tests.test_claim_evidence tests.test_source_reuse tests.test_grounded_collaboration tests.test_collaboration tests.test_specialist_agents -v
.\venv\Scripts\python.exe -X utf8 -B -m unittest discover -s tests -q

Set-Location ..\frontend
npm test
npm run lint
npm run build
~~~

协作定向测试使用假模型、InMemorySaver 和替代的业务查询，不访问真实模型、PostgreSQL 或 Milvus，覆盖按人事实隔离、冲突和明确纠正、原文主张及逐条复核、来源复用重载、变更失效、定向补证、有限返修、只读工具权限与结构化输出预算。实际三套 Agent 图与 ChatService 的离线组合测试还覆盖“首稿 → 拒绝反馈 → 新需求和证据版本 → 再确认 → 保存一次 → 重放确认被拒绝”，并检查中断、来源和阶段记录同时保留。前端测试覆盖阶段合并、分片中文 SSE、历史及折叠面板。前端浏览器检查使用 mock API/SSE；这些说明界定本组离线验证范围，不替代或否定已有真实环境联调记录，也不作为回答质量提升的证明。

真实运行前需准备项目现有业务库、checkpoint 数据库、产品/条款和 Milvus 检索资源，并检查本地 agentService/.env 的模型和检索凭据。不要用示例文件覆盖已有配置。推荐流程的三个角色分别由 `ADVISOR_PROVIDER` / `RESEARCHER_PROVIDER` / `REVIEWER_PROVIDER` 控制，转人工收集由 `HANDOFF_PROVIDER` 控制；Embedding 由 `EMBEDDING_PROVIDER` 单独控制，切换后需重建 collection 并重新导入。

~~~powershell
# 终端一：从项目根目录进入已有后端环境
Set-Location .\agentService
.\venv\Scripts\python.exe -m app.main

# 终端二：从项目根目录启动前端
Set-Location .\frontend
npm run dev -- --host 127.0.0.1
~~~

后端默认 127.0.0.1:8001，前端默认 5173；以本地环境和 Vite 实际输出为准。已有项目完整启动方式仍见根目录 README。

三 Agent 协作状态由现有 checkpoint 保存；活动版本与原文闭环需完成 V17、V18，已有库升级后从 PDF 重新导入并发布原文修订，详见 [迁移步骤](active-clause-revisions.md)。V18 不补造 legacy 身份或清空原有活动指针，指针非空仍不代表旧修订可用。后端入口当前关闭自动重载，已有服务需要重启才能加载新的 Agent 图。旧版未经独立复核或缺少有效原文身份的待确认草稿不能直接保存，需要重新生成。

## 研究失败时的输出约束

`research_products` 返回 `needs_info` / `EVIDENCE_GAP` / `STOP`，或事实登记、产品检索未通过时，工具结果统一注入 `NO_EVIDENCE_INSTRUCTION`：只说明缺口、需要补充的信息或建议转人工；禁止给出产品类别、投保年龄上限、保费是否足够、产品名称和未经条款核验的数字，不写「基于常识」的方向性说明，不生成方案确认卡。顾问的 SYSTEM_PROMPT 有同样约束，并要求不向用户复述内部校验错误、不要求照读固定句子。离线回归覆盖指令注入与身份校验；约束作用在工具指令与提示词两层，不对最终文本做关键词过滤。

## 验证范围和固有限制

- 本文的离线测试不测量真实提供商结构化输出表现、检索质量、端到端时延和费用；这些指标需结合已有联调记录与持续业务样本评估。
- 产品保费区间和 annual_premium_budget 是资料/预算分配参考，不是个性化报价；没有新增报价、核保、保证承保或适配能力。
- 代码能检查用户事实来源、对象、引用、引文和版本一致性，并强制逐条复核；仍不能自动证明每句话都被原文充分支持。复核仍是模型判断，三个角色使用同一模型时还可能共享偏差。
- 当前原文提取拒绝加密文档、任一空文本页和任何提取 warning，没有 OCR 兜底；即使通过提取，PDF 文本层的阅读顺序、表格行列关系或字符映射仍可能需要人工核对。
- 任务内公开对话、原文证据或工具返回过大仍会超预算；完整父图 checkpoint 也会增长。本改造没有新增自动摘要、历史归档或无限上下文。
- 多次研究与复核会增加调用次数、延迟和成本；未做新旧架构的准确率、延迟、费用对照实验，不承诺已获得质量提升。
- “工单”“理赔”等既有分支的权限和能力不因推荐路径改成三 Agent 而自动扩展。
