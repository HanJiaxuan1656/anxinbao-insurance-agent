# Task 3 — 前端转人工确认闭环

## 已完成

- 新增 `frontend/src/handoffDecision.ts`：转人工确认决策使用 `type: human_handoff_confirmation`，严格保留 32 位十六进制 `draft_id`；批准/取消不附加字段，修改必须携带非空 `feedback`；缺少版本或动作不在卡片允许列表时拒绝提交。
- 扩展 `frontend/src/types.ts`：加入 `ChatInterrupt`、`HandoffInterrupt`、`HandoffDecision`、`HandoffTicketRead` 与 `handoff_ticket` 附加信息类型，同时保留旧方案确认类型兼容。
- 更新 `frontend/src/api.ts`：SSE 中断解析支持转人工与旧方案两种判别联合；历史恢复可复用同一解析器；新增带 `x-user-id` 的 `getHumanTicket` 查询。
- 更新 `frontend/src/additionalInfo.ts`：识别单数 `handoff_ticket`，校验工单结构，避免把工单误识别成条款来源；重复工单事件按工单编号更新，不重复渲染。
- 更新 `frontend/src/AdvisorPage.tsx`：加入转人工确认卡的提交/修改/取消、旧卡禁用、409 刷新恢复；渲染工单编号、类别、原因、脱敏联系方式、状态、提交时间；结果卡支持按用户刷新 GET 查询，并明确“生成待处理工单不代表已接通人工”。
- 更新 `frontend/src/styles.css`：补充确认卡、工单草稿和结果卡布局。
- 新增 `frontend/tests/handoffDecision.test.mjs` 与 `frontend/tests/additionalInfo.test.mjs`，覆盖精确保留 ID/type、拒绝反馈、legacy、未知中断、单数工单归一化、条款来源隔离、事件去重等失败场景。

## 验证

- `npm test`：25/25 通过。
- `npm run lint`：通过。
- `npm run build`：通过（Vite production build）。

## 遗留

- 未进行 Browser/Playwright UI 验证；当前上下文没有 Browser 插件，主任务可在后端联调后做人工页面验证。
