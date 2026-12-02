# 人工工单客服接单台实施计划

> **For agentic workers:** 执行时按任务逐项实现，每项先写失败测试，再实现并验证。

**Goal:** 强制新人工工单包含问题与回拨电话，并提供受客服 token 保护的接单工作台，让客服查看工单、人工拨号和更新状态。

**Architecture:** 转人工收集 schema 和提示词强制问题及电话必填。独立 operator 路由用配置的 Bearer token 保护完整联系方式查询和状态更新，复用现有工单表；前端 `/operator` 只在页面状态中持有 token，定时刷新工单并提供 `tel:` 拨号链接。

**Tech Stack:** FastAPI、Pydantic Settings、SQLAlchemy async、React、Ant Design、Vite、unittest、Node test runner。

**Spec:** `docs/superpowers/specs/2026-12-02-operator-handoff-console-design.md`

## 全局约束

- 不修改 `agentService/.env`；客服令牌只通过进程环境或用户自己的本地环境配置提供。
- 用户查询 API 继续屏蔽电话和保单号；完整值只从单独的受保护客服 API 返回。
- 不增加自动外呼、短信或回电承诺。
- 不清理或覆盖工作区中已有的未提交修改。

---

### Task 1：强制转人工问题和回拨电话

**Files:**
- Modify: `agentService/app/agents/schemas.py`
- Modify: `agentService/app/modules/human_ticket/schemas.py`
- Modify: `agentService/app/agents/insurance_advisor.py`
- Test: `agentService/tests/test_human_handoff_agent.py`
- Test: `agentService/tests/test_human_ticket_service.py`

- [ ] 为缺少 `contact_phone` 的工单草稿写回归测试并确认失败。
- [ ] 将用户草稿和工单创建 schema 中电话设为必填、保留现有号码格式校验。
- [ ] 更新收集提示：问题和电话必填；姓名、保单号、方便联系时间可选。
- [ ] 运行转人工收集与工单 schema 定向测试。

### Task 2：客服工单读取与状态更新

**Files:**
- Modify: `agentService/app/core/config.py`
- Modify: `agentService/app/modules/human_ticket/repository.py`
- Modify: `agentService/app/modules/human_ticket/service.py`
- Create: `agentService/app/modules/human_ticket/operator_router.py`
- Modify: `agentService/app/main.py`
- Test: `agentService/tests/test_operator_human_tickets.py`

**Interfaces:**
- `GET /api/v1/operator/human-tickets?status=<status>`；省略 status 返回全部；认证头 `Authorization: Bearer <OPERATOR_API_TOKEN>`。
- `PATCH /api/v1/operator/human-tickets/{ticket_id}`，请求体 `OperatorTicketStatusUpdate(status: Literal["open", "in_progress", "resolved", "closed"])`。
- operator 响应使用独立 schema 返回未脱敏 `contact_phone` 和 `policy_no`；用户 schema 不变。

- [ ] 测试未配置 token 返回 503、缺失/错误 token 返回 401、正确 token 才能读到完整电话。
- [ ] 测试按状态过滤、允许的状态流转、非法状态流转 409、相同状态幂等。
- [ ] 实现 token 常量时间比较、客服查询与状态更新服务和路由。
- [ ] 将客服 router 注册到 FastAPI，运行相关后端测试。

### Task 3：客服工作台

**Files:**
- Create: `frontend/src/OperatorPage.tsx`
- Modify: `frontend/src/App.tsx`
- Modify: `frontend/src/api.ts`
- Modify: `frontend/src/types.ts`
- Modify: `frontend/src/styles.css`
- Test: `frontend/tests/api.test.mjs`
- Test: `frontend/tests/operatorTickets.test.mjs`

- [ ] 测试客服 API 请求携带 Bearer token、筛选参数和状态更新 body。
- [ ] 增加 `/operator` 页面：token 连接表单、工单状态筛选、待处理工单信息、人工拨号链接、状态按钮、错误和空状态。
- [ ] 页面连接成功后每 15 秒刷新；退出时清空页面内 token。
- [ ] 运行前端测试、lint、build。

### Task 4：演示配置和操作说明

**Files:**
- Modify: `agentService/.env.example`
- Modify: `README.md`
- Modify: `docs/demo-human-handoff.md`

- [ ] 补充 `OPERATOR_API_TOKEN` 本地配置说明、`/operator` 使用步骤、状态变化与人工拨号边界。
- [ ] 核验文档不承诺自动拨号、外部通知或真实客服 SLA。
- [ ] 运行完整后端 unittest、前端测试、lint、build 和 `git diff --check`。
