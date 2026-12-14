# Agent 工作流离线回归报告

本报告记录当前仓库中确定性工作流回归（deterministic workflow regression）的测试映射与覆盖边界，使用固定测试替身和内存依赖（部分仓储与接口测试基于内存 SQLite）。

> 2026-12-02 早期基线中的部分前置测试类名（如三角色实验期 `RealCollaborationGraphTests` 等）随架构收敛已拆分并入当前 `tests/` 各回归模块；下表已更新为与仓库现有测试代码一致的真实类与用例名称。本次另加入 47 项评测脚本测试，后端离线回归共 319 项。

| 场景 | 类别 | 状态 | 对应现存测试类与代表用例 | 检查项 |
| --- | --- | --- | --- | --- |
| 方案咨询、条款引用、拒绝重做与确认 | recommendation | passed | `test_chat_regressions.RecommendationApprovalRoundTripTests.test_clause_query_plus_recommend_persists_sources_across_interrupt_reject_and_approve` | citations、side_effects、confirmation |
| 方案确认决策分支与未调用工具自动补推 | confirmation | passed | `test_plan_decision.PlanDecisionTests.test_reject_returns_command_back_to_recommendation`、`test_chat_regressions.RecommendationApprovalRoundTripTests.test_retries_save_insurance_plan_when_model_claims_draft_without_tool_call` | confirmation、side_effects |
| 旧草稿与重复确认提交拦截 | confirmation | passed | `test_chat_regressions.ChatHttpTests.test_decision_with_stale_or_missing_draft_id_returns_409`、`test_chat_regressions.RecommendationApprovalRoundTripTests.test_recommend_persists_candidates_keeps_interrupt_and_approves` | authorization、confirmation、side_effects |
| 转人工信息收集、轮次熔断与中断确认 | human_handoff | passed | `test_handoff_flow.HumanHandoffAgentTests.test_subgraph_executes_save_handoff_draft_and_exits`、`test_handoff_flow.HandoffGraphTests.test_confirm_handoff_approve_creates_ticket_with_thread_and_draft`、`test_handoff_flow.HandoffGraphTests.test_confirm_handoff_reject_returns_to_collection` | handoff、confirmation、side_effects |
| 智能理赔消息清洗、草稿校验与幂等建单 | claim | passed | `test_claim_flow.ClaimAgentTests.test_subgraph_executes_save_claim_draft_and_exits`、`test_claim_flow.ClaimAgentTests.test_save_claim_draft_returns_friendly_validation_error_on_non_uuid`、`test_claim_flow.ClaimGraphTests.test_confirm_claim_approve_persists_with_edited_payload` | claim、confirmation、side_effects |
| 客服工单与理赔审核状态流转及脱敏隔离 | operator_workflow | passed | `test_agent_ticket_api.AgentTicketApiTests.test_update_status_and_note_are_persisted`、`test_agent_ticket_api.AgentTicketApiTests.test_user_endpoint_still_masks_sensitive_fields`、`test_claim_flow.AgentClaimApiTests.test_claim_review_transitions_validation_and_user_visibility` | handoff、claim、side_effects |
| 用户资源归属与工作台密钥鉴权 | authorization | passed | `test_human_ticket_service.HumanTicketServiceTests.test_list_and_get_enforce_ownership`、`test_agent_ticket_api.AgentTicketApiTests.test_missing_or_wrong_key_is_rejected`、`test_claim_flow.AgentClaimApiTests.test_missing_wrong_or_unconfigured_key_is_rejected` | authorization |

评测脚本的回归用例见 [`test_eval_e2e.py`](../../agentService/tests/test_eval_e2e.py)。覆盖 SSE 采集与末轮确认、引用与业务动作检查、历史档案重算、缺失标注及运行元数据校验。

## 复现方式

```bash
cd agentService
DASHSCOPE_API_KEY=ci-placeholder python -B -m unittest discover -s tests
```

## 结果边界

- 这组离线回归验证固定流程、工具契约、中断确认边界、引用隔离持久化与权限状态机是否符合预期。
- 它不证明真实模型回答准确率、生产任务成功率，也不估算 token 成本或线上请求延迟；真实模型对话指标见 [`e2e-multiturn-report.md`](e2e-multiturn-report.md)。
