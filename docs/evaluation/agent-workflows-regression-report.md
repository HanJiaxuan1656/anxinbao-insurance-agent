# Agent 工作流离线回归报告

本报告是 deterministic workflow regression（确定性工作流回归），使用固定测试替身和内存依赖。

- 场景通过率：6/6（100.0%）
- 断言通过率：10/10（100.0%）
- 引用场景通过率：1/1（100.0%）
- 副作用边界场景通过率：5/5（100.0%）
- 场景耗时 p50 / p95：53.50 / 253.47 ms（仅本机回归耗时）

| 场景 | 类别 | 状态 | 检查项 | 耗时 ms |
| --- | --- | --- | --- | ---: |
| 方案研究、独立复核与确认 | recommendation | passed | citations、side_effects、confirmation | 314.90 |
| ↳ `test_real_collaboration_graph.RealCollaborationGraphTests.test_real_agents_research_review_reject_and_reapprove_one_saved_draft` | | passed | | 312.38 |
| 旧方案确认与重复提交保护 | confirmation | passed | authorization、side_effects、confirmation | 25.64 |
| ↳ `test_confirmation_versions.ConfirmationGraphTests.test_real_checkpoint_rejects_old_tab_and_completed_replay` | | passed | | 24.53 |
| 转人工信息收集与确认中断 | human_handoff | passed | handoff、confirmation、side_effects | 49.03 |
| ↳ `test_human_handoff_agent.HandoffDraftTests.test_prepared_draft_survives_collection_subgraph_boundary` | | passed | | 45.05 |
| ↳ `test_human_handoff_agent.HandoffDraftTests.test_llm_cannot_create_handoff_draft_without_callback_phone` | | passed | | 1.73 |
| 转人工确认、落库与重放保护 | human_handoff | passed | handoff、confirmation、side_effects | 57.96 |
| ↳ `test_human_handoff_confirmation.HandoffConfirmationTests.test_real_checkpoint_approval_persists_ticket_card_and_rejects_replay` | | passed | | 36.39 |
| ↳ `test_human_handoff_confirmation.HandoffConfirmationTests.test_reject_feedback_reaches_collection_as_latest_human_message` | | passed | | 19.36 |
| 客服联系结果与工单状态流转 | operator_workflow | passed | handoff、side_effects | 69.21 |
| ↳ `test_operator_human_tickets.OperatorHumanTicketTests.test_contact_events_record_follow_up_and_terminal_outcomes` | | passed | | 52.05 |
| ↳ `test_operator_human_tickets.OperatorHumanTicketTests.test_event_is_written_with_ticket_status_and_appears_in_operator_list` | | passed | | 17.07 |
| 用户工单归属与客服令牌校验 | authorization | passed | authorization | 18.88 |
| ↳ `test_human_ticket_service.HumanTicketServiceTests.test_list_and_get_enforce_ownership` | | passed | | 7.13 |
| ↳ `test_operator_human_tickets.OperatorHumanTicketTests.test_operator_endpoints_reject_missing_or_wrong_token` | | passed | | 11.62 |

## 结果边界

- 这组离线评测验证固定流程、工具交互、确认边界、引用保存和权限断言是否符合测试预期。
- 它不证明真实模型回答准确率、生产任务成功率，也不估算 token 成本。
- p50 / p95 只反映本机回归执行时间，不代表线上请求延迟。
