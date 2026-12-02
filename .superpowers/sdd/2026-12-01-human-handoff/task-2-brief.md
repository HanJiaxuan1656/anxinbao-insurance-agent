### Task 2: LangGraph handoff draft and confirmation flow

Files:
- Create agentService/app/modules/human_ticket/confirmation.py
- Modify agentService/app/agents/schemas.py
- Modify agentService/app/agents/tools.py
- Modify agentService/app/agents/orchestrator.py
- Modify agentService/app/agents/insurance_advisor.py
- Modify agentService/app/modules/chat/schemas.py
- Modify agentService/app/modules/chat/service.py
- Tests agentService/tests/test_human_handoff_agent.py and test_human_handoff_confirmation.py

Interfaces:
- State field pending_handoff: optional dict or None.
- prepare_handoff_ticket(request, runtime) returns a Command and creates a server-owned draft without database writes.
- confirm_handoff_node interrupts with type human_handoff_confirmation, validates draft id/action, creates or retrieves the ticket on approve, clears the draft, and emits additional_info with handoff_ticket.
- require_matching_handoff_draft raises an ApplicationError with HTTP 409 semantics for stale, missing, or legacy decisions.
- ChatRequest accepts approve, reject, and discard for both plan and handoff confirmations; reject supports reject_reason or feedback.

Steps:
- [ ] Write failing tests for draft creation, interrupt contents, approve, discard, stale decision, and replay idempotency.
- [ ] Run focused tests and verify missing state/tool/helper/node failures.
- [ ] Implement validation helper and prepare_handoff_ticket tool; do not write database data before approval.
- [ ] Replace fixed human_handoff_node with a handoff agent or small subgraph that collects missing reason/contact fields and calls the prepare tool.
- [ ] Implement confirm_handoff_node with interrupt payload containing type, draft_id, ticket, confirm_info, and actions.
- [ ] On approve call HumanTicketService.create_or_get_ticket; on reject route back to collection; on discard clear draft.
- [ ] Extend pre-stream stale checking so a handoff decision cannot approve a plan draft and vice versa.
- [ ] Run focused tests and the full backend suite.
- [ ] Commit with message feat: add human handoff confirmation flow.

---

