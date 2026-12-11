# frontend

React + TypeScript + Ant Design 保险商城和智能顾问前端。

## 本地运行

```powershell
npm install
npm run dev
```

访问：

```text
http://localhost:5173
```

## 常用脚本

```powershell
node --experimental-strip-types --test tests/*.test.ts  # 运行前端单元测试
npm run lint   # ESLint 代码检查
npm run build  # TypeScript 类型检查 + Vite 生产构建
```

## 登录与鉴权

前端通过 `AuthModal` 对接后端 `/api/v1/auth/register` 与 `/api/v1/auth/login`，将 `accessToken` 与用户信息保存在 `localStorage`（键 `insurance-mall-auth-v3`），所有受保护业务请求与 SSE 对话均携带 `Authorization: Bearer <token>`，并在启动时通过 `/api/v1/auth/me` 校验登录态有效性。

## 个人中心与方案 / 工单交互

- **个人中心（`/profile`）**：商城首页与顾问页顶栏均提供「个人中心」入口（支持 `?tab=policies|orders|plans|claims|tickets` 同步）。聚合展示账户概览与五类记录：
  - **我的保单 / 我的订单**：分别通过 `/api/v1/policies` 与 `/api/v1/orders` 查询电子保单与投保订单，支持查看详情抽屉；
  - **我的方案**：通过 `/api/v1/insurance-plans` 查看与删除未投保方案，跳转 `/apply?...&from=profile` 完成投保后可返回 `/profile?tab=plans`；
  - **理赔记录**：通过 `/api/v1/claims` 查看案件与进度，并支持对名下保障中（`active`）保单发起演示理赔申请（`POST /api/v1/claims`）；
  - **人工工单**：通过 `/api/v1/human-tickets` 查看历史转人工工单状态与客服处理说明。
- **顾问页卡片与抽屉**：`AdvisorPage` 依据 SSE `interrupt` 事件的 `interrupt_type` 分流确认卡片：`plan_confirm` 渲染方案确认卡，`handoff_confirm` 渲染 `HandoffConfirmCard`（咨询类型、联系人、电话、关联保单号、方便回电时间与问题描述均可直接在卡片上编辑，提交前由 `validateHandoffDraftForm` 校验，只提供「确认提交工单」与「暂不提交」两个动作）。顶栏「我的方案」与「人工工单」抽屉亦保留作为对话过程中的快捷查看入口（从 `/apply` 返回 `/advisor?drawer=plans` 时自动展开抽屉刷新最新状态）；「继续调整」弹窗仅用于方案确认卡。

前端单元测试 24 项覆盖中断识别、工单表单规范化与校验、决策载荷构建、会话隔离、方案状态标签与删除权限边界、SSE 错误状态码解析、个人中心页签解析与保单/订单/理赔状态映射及理赔表单校验，以及客服工单状态标签、筛选与提交校验。

## 客服工作台

`/agent/tickets` 是独立页面，直接输入 URL 进入，商城首页不放入口、不读取登录态。页面先要求输入 `AGENT_TICKET_KEY`（存 `sessionStorage`，关闭标签页失效），校验通过后展示全量工单表格、状态筛选与处理抽屉；客服端点返回完整手机号与保单号，用户侧工单接口仍脱敏。`api.ts` 的 `listAgentTickets` / `updateAgentTicket` 为每个请求附加 `X-Agent-Key` 头，`agentTicketState.ts` 提供状态标签、筛选与提交校验纯函数。

## 后端地址配置

本地开发默认代理到 `http://127.0.0.1:8001`。如需覆盖，复制 `.env.example` 为 `.env.local` 后修改 `VITE_BACKEND_HOST` 和 `VITE_BACKEND_PORT`。

容器运行时通过 `BACKEND_HOST` 和 `BACKEND_PORT` 配置 Nginx 代理目标，默认值为 `backend:8001`。
