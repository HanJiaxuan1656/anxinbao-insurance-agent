# 人工工单客服接单台设计

## 目标

用户转人工时必须提供可回拨手机号和明确问题。用户确认后生成待处理工单；客服可在独立工作台查看未脱敏联系方式、人工拨号并推进工单状态。

## 边界

- `contact_phone` 与 `reason` 均为新工单必填；联系人姓名、保单号和方便联系时间可选。既有数据库中的历史工单仍可能没有联系电话，客服工作台应显示“无电话”，不提供拨号链接。
- 用户确认工单后只落库为 `open`，不会自动拨号、发送短信或保证回电时限。
- 客服工作台位于 `/operator`，后端通过环境变量 `OPERATOR_API_TOKEN` 配置的 Bearer token 保护；token 未配置时客服 API 关闭。前端只在当前页面内存保存 token。
- 客服可按状态查询工单；状态允许 `open -> in_progress -> resolved|closed`，`resolved -> in_progress` 作为重新打开；`closed` 为终态。重复提交相同状态为幂等操作。
- 工单列表每 15 秒刷新；拨号由客服点击 `tel:` 链接后使用本机电话/软电话完成。
- 普通用户 API 继续脱敏电话和保单号；未授权或未配置 token 的客服 API 不返回工单数据。

## 接口

- `GET /api/v1/operator/human-tickets?status=open|in_progress|resolved|closed`：Bearer 认证后返回客服所需的完整联系方式。省略 `status` 返回全部。
- `PATCH /api/v1/operator/human-tickets/{ticket_id}`：Bearer 认证，JSON body 为 `{"status": "in_progress"}` 等合法目标状态；非法状态转换返回 409。

## 验收

1. 不提供问题或手机号时不能生成可确认草稿；合法手机号和问题可完成现有确认流程。
2. 普通用户列表仍然看不到完整手机号。
3. 缺失或错误客服 token 时客服 API 不返回工单资料；token 未配置时 API 返回 503。
4. 正确 token 可读取完整电话、状态筛选并更新工单；无效状态转换返回 409。
5. `/operator` 工作台展示待处理工单、手机号、点击拨号、状态操作和 15 秒自动刷新。
6. 后端回归、前端测试、lint 和构建通过。
