# Task 4 report — API boundary, demo documentation, and release verification

> 阶段快照：本报告记录 2026-12-01 的实现状态。2026-12-02 已新增客服接单工作台（`/operator`、Bearer token、联系结果时间线与状态流转），下文「当前没有坐席端」「没有状态更新入口」以及 Follow-up 只描述当时边界。当前能力以根目录 `README.md` 与 `docs/demo-human-handoff.md` 为准。

## Scope

本次只处理文档、发布说明和理赔下载占位符边界，没有修改人工工单的业务实现、数据库模型或 React 工单确认逻辑。工作基于当前共享工作区的实际代码和既有 Task 1–3 结果。

## Changed

- 新增 `docs/demo-human-handoff.md`：记录全新数据库与已有数据库的迁移方式、真实演示提示词、草稿/确认/拒绝/取消状态、JSON 确认接口、GET 查询接口、脱敏字段、幂等规则和当前未接入的客服边界。
- 更新 `README.md`：
  - 明确 `init/01-init-biz-schema.sql` 已包含人工工单表，已有数据库使用 `V15__human_handoff_tickets.sql` 增量迁移，不应重新执行全量初始化；
  - 明确 `open` 只表示已确认并落库，当前没有坐席端、状态变更 API、通知、回电或 CRM；
  - 补充 JSON 工单确认接口只接受当前会话、确认类型和服务端 `draft_id`；
  - 把理赔流程和下载占位符标为尚未接入。
- 修改 `frontend/src/MarkdownMessage.tsx`：仓库没有 `/api/v1/claim-guides/application-form` 路由，原先把 `{{download_url}}` / `{{download_uri}}` 替换成该不存在地址会产生误导性 404。现在将其渲染为不可点击的“理赔申请表下载功能尚未接入”提示，并保留普通安全链接的原有行为。

## 实际状态边界

- 转人工流程已实现本地工单收集、服务端草稿、父图确认中断、审批后的持久化、`(thread_id, draft_id)` 幂等和用户归属查询。
- 审批后状态固定创建为 `open`，前端显示“待人工处理”；数据库虽然允许 `in_progress`、`resolved`、`closed`，当前应用没有状态更新入口。
- 理赔节点仍返回固定文案，未实现报案、材料校验、理赔进度或申请表下载。
- 项目仍沿用演示用 `x-user-id` 请求头，README 和演示文档均未把它描述为生产认证方案。

## Verification

- `frontend`: `npm run build` 通过，TypeScript 和 Vite 构建完成。
- `git diff --check` 通过（工作区其他未提交修改保留）。
- 文档中的 API、迁移路径、状态和字段均按当前 `human_ticket` 模块、LangGraph 确认节点和前端类型实现核对。

## Follow-up

如果后续接入真实客服系统，需要新增坐席/通知适配层和状态变更 API，并明确谁有权把工单从 `open` 推进到其他状态；这不属于当前演示流程。
