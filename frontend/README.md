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

## 投保与补报

试算页按后端提供的选项限制保额、免赔额和职业，并按年龄和保障期限同步可选缴费期间。免健康告知产品跳过健康问卷，仍须确认客户告知。要求监护人投保的产品需分别填写监护人与被保人信息。个人中心和对话卡片均可用北京时间填写出险时间，已到期保单补报时必填。

## 个人中心与方案 / 工单交互

- **个人中心（`/profile`）**：商城首页与顾问页顶栏均提供「个人中心」入口（支持 `?tab=policies|orders|plans|claims|tickets` 同步）。聚合展示账户概览与五类记录：
  - **我的保单 / 我的订单**：分别通过 `/api/v1/policies` 与 `/api/v1/orders` 查询电子保单与投保订单，支持查看详情抽屉；
  - **我的方案**：通过 `/api/v1/insurance-plans` 查看方案，仅全未投保且无待支付订单的方案可删除。「继续投保」会在 `/apply` 恢复对应的待支付订单，取消后刷新方案状态；
  - **理赔记录**：通过 `/api/v1/claims` 查看案件、审核进度、审核意见与最近审核时间，并支持对名下保障中保单报案和补报已到期保单保障期内的事故（`POST /api/v1/claims`）；
  - **人工工单**：通过 `/api/v1/human-tickets` 查看历史转人工工单状态与客服处理说明。
- **顾问页卡片与抽屉**：`AdvisorPage` 依据 SSE `interrupt` 事件的 `interrupt_type` 分流确认卡片：`plan_confirm` 渲染方案确认卡，`claim_confirm` 渲染 `ClaimConfirmCard`（支持选择关联保单、修改出险时间、金额与出险说明并由 `validateClaimDraftForm` 校验），`handoff_confirm` 渲染 `HandoffConfirmCard`（咨询类型、联系人、电话、关联保单号、方便回电时间与问题描述均可直接在卡片上编辑，提交前由 `validateHandoffDraftForm` 校验）。工单与理赔卡片均只提供「确认提交」与「暂不提交」两个动作。顶栏「我的方案」与「人工工单」抽屉亦保留作为对话过程中的快捷查看入口（从 `/apply` 返回 `/advisor?drawer=plans` 时自动展开抽屉刷新最新状态）；「继续调整」弹窗仅用于方案确认卡。

方案变更由 `PlanChangeCard` 展示新旧内容或待删清单。核保复议预填仅保存在 React 内存中。个人中心同一报案表单重试复用 `client_request_id`。两个工作台更新时都要传打开表单时的 `expected_updated_at`。流式回复提前结束时同步会话，不自动重发业务操作。

前端单元测试 68 项覆盖中断识别（方案 / 理赔 / 转人工）、理赔与工单表单规范化及校验、决策载荷构建、会话隔离、方案状态标签与删除权限边界、续付时核对订单明细与推荐快照、报价数字类型和零免赔额校验、试算回退恢复、周岁严格匹配与保障期限展示、分页参数校验与切片及单页/空数据页码收敛、产品展示页每页条数选项、SSE 错误状态码解析、个人中心页签解析、保单/订单/理赔状态映射、中文/英文画像格式化与理赔表单校验，以及客服工单与理赔审核的状态流转、筛选与提交校验。

## 客服与理赔工作台

`/agent/tickets` 与 `/agent/claims` 是独立后台工作台页面，商城首页顶栏与页脚均提供「客服工作台」直达入口，不依赖用户登录态。页面默认自动预填演示密钥 `hm-insurance-agent-key-change-me`（可通过 `VITE_AGENT_TICKET_KEY` 覆盖，存 `sessionStorage`，关闭标签页失效），校验通过后可在顶部 Tab 切换「人工工单处理」与「理赔审核工作台」：工单端点返回完整手机号与保单号（用户侧仍脱敏）；理赔审核端点支持跨用户查看全部理赔案件、按状态筛选、核定金额、填写审核备注并推进状态（`submitted → reviewing → approved / rejected → paid`）。`api.ts` 为所有工作台请求附加 `X-Agent-Key` 头，`agentTicketState.ts` 与 `agentClaimState.ts` 分别提供工单与理赔的状态标签、流转约束、筛选与提交校验纯函数。

理赔和工单每次打开详情时都会建立独立的编辑上下文。提交后可以关闭详情或打开另一条记录，先前的响应不会覆盖新表单。当前理赔表单若与其他窗口的更新冲突，工作台会关闭过期表单并刷新列表，提示重新核对。

保单卡片和详情使用出单时的被保人资料。旧保单有原始报价时从中读取同一组字段，不再混入推荐时的资料。仅有方案画像时标明“历史方案画像（仅供参考）”。

## 后端地址配置

本地开发默认代理到 `http://127.0.0.1:8001`。如需覆盖，复制 `.env.example` 为 `.env.local` 后修改 `VITE_BACKEND_HOST` 和 `VITE_BACKEND_PORT`。

容器运行时通过 `BACKEND_HOST` 和 `BACKEND_PORT` 配置 Nginx 代理目标，默认值为 `backend:8001`。
