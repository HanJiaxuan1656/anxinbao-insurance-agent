# 转人工工单与客服工作台演示

本地演示流程要求用户提交明确的问题和可回拨手机号。用户在聊天确认卡片确认后，工单以 `open` 状态落库；客服登录独立的 `/operator` 工作台后查看完整联系方式并手动拨打。应用不自动拨号、不发送短信或其他通知，也不承诺回电时限，尚未接入真实坐席系统或 CRM。

## 数据库准备

全新数据库按 README 中的顺序执行两个初始化脚本。`deploy/postgres/init/01-init-biz-schema.sql` 已包含 `human_handoff_tickets` 与 `human_handoff_ticket_events` 两张表，`02-init-agent-schema.sql` 创建 LangGraph 检查点表。

已有业务库按当前版本执行增量迁移，不需要重建数据库或清空聊天数据。尚未安装人工工单表时，依次执行 V15 和 V16：

~~~powershell
psql -h <db-host> -p 5432 -U <db-user> -d <db-name> -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V15__human_handoff_tickets.sql
psql -h <db-host> -p 5432 -U <db-user> -d <db-name> -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V16__human_handoff_ticket_events.sql
~~~

如果该业务库已经执行过 V15，只需要执行 V16：

~~~powershell
psql -h <db-host> -p 5432 -U <db-user> -d <db-name> -v ON_ERROR_STOP=1 -f deploy/postgres/migrations/V16__human_handoff_ticket_events.sql
~~~

V16 会扩展工单状态约束并创建追加式联系记录表；已有工单及其状态（包括旧 `closed`）保持原样，旧工单没有联系记录，也不会被猜测补成“用户撤回”。迁移可重复执行。迁移成功后重启后端，使应用加载新路由和图节点；前端重新启动或重新构建即可。

## 配置客服访问令牌

后端从 `agentService/.env` 或进程环境读取 `OPERATOR_API_TOKEN`。为本地演示生成一个随机长令牌并仅保存在服务端配置中；不要提交真实令牌，也不要放入前端环境变量或仓库文档。`agentService/.env.example` 中只提供占位值。若未配置令牌，客服 API 返回 `503` 并保持关闭；配置后工作台请求必须携带 `Authorization: Bearer <OPERATOR_API_TOKEN>`。

## 端到端演示

### 1. 触发人工服务并提供必填信息

在新会话中发送明确的人工服务请求，例如：

~~~text
我想转人工，帮我处理一份保单的理赔问题。
~~~

路由器会把消息送到 `human_handoff` 子图。若具体问题或回拨手机号缺失，助手会继续追问；不能在缺少任一必填项时生成确认草稿。姓名、保单号和方便联系时间是选填项，用户可不提供。可使用如下演示信息：

~~~text
问题是理赔材料不知道怎么准备。请用手机号 13800138000 回电，保单号 P-2026-0001，工作日晚上比较方便。
~~~

### 2. 核对并确认工单

当具体问题与有效电话齐备后，`prepare_handoff_ticket` 只生成服务端拥有的 `pending_handoff` 草稿，不写工单表。父图随后发出 `human_handoff_confirmation` 中断，前端展示服务类型、问题摘要和脱敏后的联系电话/保单号，并提供确认、修改或取消操作。草稿中的 `_draft_id` 由服务端生成，前端只能原样回传。

点击“确认提交工单”后，工单创建成功并显示 `open`（待人工处理）。用户侧仍只看到脱敏联系方式；客服工作台才显示完整联系电话。

聊天页面使用 `POST /api/v1/chat` 的 SSE 确认路径。若需独立验证确认 API，可提交当前会话和确认卡片里的服务端草稿标识；接口不接收客户端自行拼装的工单字段：

~~~http
POST /api/v1/human-tickets
x-user-id: 1
Content-Type: application/json

{
  "thread_id": "<当前会话 UUID>",
  "decision": {
    "type": "human_handoff_confirmation",
    "action": "approve",
    "draft_id": "<确认卡片中的 draft_id>"
  }
}
~~~

### 3. 客服查看、拨号和处理工单

在浏览器打开 `http://127.0.0.1:5173/operator`，输入后端配置的客服令牌并连接。工作台可以按工单状态筛选，并约每 15 秒刷新一次。客服选中工单后可查看完整手机号、问题、用户选填的保单号和方便联系时间；点击手机号链接由浏览器交给本机电话应用或软电话，客服确认后人工拨打。

用户确认工单时状态为 `open`（待处理）。客服接单后是 `in_progress`（处理中）。每次电话或沟通后，客服通过“记录联系结果”追加一条不可覆盖的联系记录；记录包含结果、服务器记录时间、可选备注和可选下次跟进时间。结果和状态同步更新：

- `contact_no_answer`（未接通）→ `in_progress`，继续跟进；
- `follow_up_needed`（问题仍需跟进）→ `in_progress`，可填写下次联系时间；
- `user_withdrew`（用户明确表示不再需要）→ `withdrawn`（用户已撤回）；
- `issue_resolved`（问题已解决）→ `resolved`（已解决）；
- `representative_requested`（需要客服代表）→ `pending_representative`（待客服代表接手）。此状态只进入待接手队列，不会自动分配具体人员或通知代表。代表接手后可将工单更新为 `in_progress`。

未接通和问题仍需跟进不会把工单标成已解决或关闭。用户明确撤回与客服确认问题已解决分别有独立状态。旧版 `closed` 仅作为历史状态保留，不回填关闭原因，也不再显示含义不明的“关闭工单”操作。用户撤回和历史关闭都不能继续写入联系记录；已解决工单可重新跟进。系统不会自动拨号、通知用户或保证客服在指定时间内回拨。

客服 API 也可以通过以下接口访问，均需设置 `Authorization: Bearer <OPERATOR_API_TOKEN>`：

~~~http
GET /api/v1/operator/human-tickets?status=open
PATCH /api/v1/operator/human-tickets/<ticket UUID>
Content-Type: application/json

{"status":"in_progress"}
~~~

记录一次联系结果并同步更新状态：

~~~http
POST /api/v1/operator/human-tickets/<ticket UUID>/events
Authorization: Bearer <OPERATOR_API_TOKEN>
Content-Type: application/json

{
  "outcome": "contact_no_answer",
  "note": "无人接听，稍后再联系",
  "follow_up_at": "2026-12-03T09:00:00+08:00"
}
~~~

`outcome` 可用 `contact_no_answer`、`follow_up_needed`、`user_withdrew`、`issue_resolved`、`representative_requested`。`note` 最多 1000 字；`follow_up_at` 是可选的下次联系时间。客服工作台会返回每张工单的完整 `events` 时间线。旧工单的 `events` 为空，因为系统没有它们之前的拨号记录。

省略筛选参数 `status` 时返回全部状态工单。可筛选 `open`、`in_progress`、`resolved`、`withdrawn`、`pending_representative` 和历史 `closed`。未配置令牌时返回 `503`；缺失或无效令牌返回 `401`；终态工单追加联系记录或非法更新返回 `409`。该演示令牌是共享 Bearer 凭据，不具备生产坐席系统的个人账号、分级授权、操作审计或轮班管理能力。

### 4. 用户侧查询

用户侧接口仍按 `x-user-id` 查询归属工单，电话和保单号始终脱敏：

~~~http
GET /api/v1/human-tickets
x-user-id: 1
~~~

~~~http
GET /api/v1/human-tickets/<ticket UUID>
x-user-id: 1
~~~

当前身份机制沿用项目演示约定：`x-user-id` 来自前端本地会话，不是经过服务端签名校验的 JWT；不要将其视作生产权限方案。

## 其他分支和状态边界

| 场景 | 实际行为 |
| --- | --- |
| 具体问题缺失 | 子图继续追问，不创建草稿或工单 |
| 回拨手机号缺失或格式无效 | 子图继续追问，不创建草稿或工单 |
| 姓名、保单号或方便联系时间未提供 | 可继续生成草稿并进入确认 |
| 点击“修改信息” | 清除旧草稿，把反馈交回收集子图，重新生成新草稿 |
| 点击“取消转人工” | 清除草稿，不写工单表 |
| 确认卡片期间发送新的普通消息 | 路由节点清除残留草稿，避免旧卡片重复出现 |
| 过期、已消费或跨流程 `draft_id` | 在 SSE/副作用开始前返回 JSON `409`，错误码为 `STALE_HANDOFF_DECISION` |
| 业务提交成功但 checkpoint 未写入，导致确认节点重放 | 服务端按同一 `(thread_id, draft_id)` 返回已创建的工单，不重复插入 |
| 客户端对已经完成的确认卡片再次提交 | 仍按过期确认处理并返回 JSON `409`；客户端应刷新会话或查询工单状态 |
| 其他用户读取或确认工单 | 按归属校验拒绝，避免跨用户读取 |
| 客服令牌未配置或错误 | 客服工单接口分别返回 `503` 或 `401`，不返回工单资料 |
| 客服重复提交当前状态 | 幂等返回当前工单 |

## 理赔流程与下载链接的边界

路由器目前仍把理赔意图送到固定文案节点，理赔业务、材料校验和申请表接口尚未实现。前端 Markdown 中可能出现的 `{{download_url}}` / `{{download_uri}}` 占位符不会被替换成不存在的 `/api/v1/claim-guides/application-form` URL；现在会显示“理赔申请表下载功能尚未接入”的不可点击提示。

## 演示检查清单

- [ ] 新会话中能触发 `human_handoff` 子图，并在问题或手机号缺失时追问。
- [ ] 联系方式齐全后出现确认卡片，卡片中的电话和保单号已脱敏。
- [ ] 未点击确认前，数据库中没有对应工单。
- [ ] 确认后出现工单编号和“待人工处理”状态。
- [ ] 刷新会话后工单卡片仍存在，用户侧电话仍脱敏。
- [ ] 未配置客服令牌时客服 API 返回 `503`，错误或缺失令牌返回 `401`。
- [ ] 使用正确令牌进入 `/operator`，能查看完整电话、按状态筛选并人工拨号。
- [ ] 客服能记录未接通、仍需跟进、用户撤回、问题解决或待客服代表接手，状态与时间线记录一致。
- [ ] 联系记录包含服务端时间；客服备注和下次联系时间可选，并能在工单历史中回看。
- [ ] 用户撤回与问题解决状态各自独立；需要客服代表时只进入待接手队列，不宣称已实际分派。
- [ ] 历史 `closed` 工单保持原状态且没有被猜测补写联系结果；新工作台不提供笼统的关闭操作。
- [ ] 重复确认不会产生第二条工单，重复设置状态保持幂等。
- [ ] 使用其他 `x-user-id` 查询不到原工单。
- [ ] 过期 `draft_id` 得到 JSON `409`，而不是启动一条新的 SSE。
- [ ] 理赔申请表占位符显示未接入提示，不会打开伪造的下载地址。
