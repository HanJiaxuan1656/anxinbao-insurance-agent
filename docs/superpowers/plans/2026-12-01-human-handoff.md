# Human Handoff Workflow Implementation Plan

> For agentic workers: use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax.

**Goal:** Replace the fixed human-handoff response with a persisted, confirmed support-ticket workflow that collects missing information, creates a ticket idempotently, exposes status through the API, and renders the result in the existing SSE chat UI.

**Architecture:** Keep routing in the existing LangGraph parent graph. Add a handoff agent that gathers structured fields and prepares a server-owned draft; a parent confirm_handoff interrupt owns approve/reject/discard. Persist approved tickets in PostgreSQL through a dedicated module and expose read/status endpoints. Reuse the existing SSE interrupt and additional_info channels, draft-id validation pattern, session lock, and user-scoped repository conventions.

**Tech Stack:** FastAPI, SQLAlchemy async, PostgreSQL, LangGraph/LangChain tools, Pydantic, React 18 + TypeScript + Ant Design, Node test runner, Python unittest.

**Spec:** Approved in chat on 2026-12-01; design is the prior assistant message describing v1 handoff ticket + draft confirmation + persistence.

## Global Constraints

- Do not overwrite or reset unrelated pre-existing working-tree changes.
- Do not trust model-supplied user identity, ticket id, status, or draft id; server owns those values.
- Do not create a database ticket before the user approves the current draft.
- A repeated approval for the same thread_id + draft_id must return the existing ticket instead of creating a duplicate.
- Store only fields needed for demo support; mask contact phone and policy number in API/UI responses and logs.
- Existing insurance-plan confirmation behavior and SSE event formats must remain compatible.
- Every production behavior added in this feature must have a focused regression test written before implementation.

---

### Task 1: Ticket domain schema, persistence, and API contract

Files:
- Create agentService/app/modules/human_ticket/__init__.py
- Create agentService/app/modules/human_ticket/models.py
- Create agentService/app/modules/human_ticket/schemas.py
- Create agentService/app/modules/human_ticket/repository.py
- Create agentService/app/modules/human_ticket/service.py
- Create agentService/app/modules/human_ticket/router.py
- Modify agentService/app/main.py
- Modify deploy/postgres/init/01-init-biz-schema.sql
- Test agentService/tests/test_human_ticket_service.py

Interfaces:
- HandoffTicketCreate(category, reason, contact_name=None, contact_phone=None, policy_no=None, preferred_time=None) validates category/reason and normalizes whitespace.
- HandoffTicketRead exposes id, thread_id, category, reason, masked contact/policy fields, status, created_at, and updated_at.
- HumanTicketService.create_or_get_ticket(user_id, thread_id, draft_id, data) is idempotent on thread_id + draft_id.
- HumanTicketService.list_tickets(user_id) and get_ticket(user_id, ticket_id) enforce ownership.
- Routes: POST /api/v1/human-tickets, GET /api/v1/human-tickets, GET /api/v1/human-tickets/{ticket_id}.

Steps:
- [ ] Write failing persistence and masking tests for idempotent creation, masking, cross-user access, and invalid input.
- [ ] Run .\\venv\\Scripts\\python.exe -B -m unittest tests.test_human_ticket_service -v and verify expected import/attribute failures.
- [ ] Implement model, schemas, repository, service, masking, and unique constraint on thread_id + draft_id using existing SQLAlchemy patterns.
- [ ] Register HTTP routes in app/main.py using current x-user-id convention.
- [ ] Add human_handoff_tickets table and indexes to deploy/postgres/init/01-init-biz-schema.sql.
- [ ] Run focused tests, then .\\venv\\Scripts\\python.exe -B -m unittest discover -s tests -q.
- [ ] Commit with message feat: add persisted human handoff tickets.

---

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

### Task 3: SSE and React handoff card

Files:
- Modify frontend/src/types.ts
- Modify frontend/src/additionalInfo.ts
- Modify frontend/src/planDecision.ts if shared decision builder is extracted
- Modify frontend/src/api.ts
- Modify frontend/src/AdvisorPage.tsx
- Modify frontend/src/styles.css
- Tests frontend/tests/handoffDecision.test.mjs and additionalInfo.test.mjs

Interfaces:
- HandoffInterrupt has type, draft_id, ticket, confirm_info, and action.
- HandoffDecision has action, draft_id, and optional reject_reason.
- AdditionalInfo gains type handoff_ticket with a HandoffTicket object.
- normalizeAdditionalInfo recognizes handoff_ticket.

Steps:
- [ ] Write failing tests for exact draft-id preservation, reject validation, ticket-event normalization, and legacy/missing draft behavior.
- [ ] Run focused npm tests and verify failures.
- [ ] Implement discriminated interrupt/decision types and normalization while preserving plan behavior.
- [ ] Reuse the existing plan confirmation interaction pattern for submit, continue editing, and cancel.
- [ ] Render ticket id, masked contact values, status, category, and created time from additional_info.
- [ ] Run npm test, npm run lint, and npm run build.
- [ ] Commit with message feat: render human handoff confirmation and ticket cards.

---

### Task 4: API regression, demo documentation, and release verification

Files:
- Modify agentService/tests/README.md
- Modify README.md
- Create docs/demo-human-handoff.md
- Create or modify agentService/tests/test_human_ticket_http.py
- Modify frontend/src/MarkdownMessage.tsx only if unsupported claim-form URL is still exposed.

Steps:
- [ ] Write failing HTTP tests for create/list/get ownership and handoff stale decision returning JSON 409 before SSE.
- [ ] Run focused HTTP tests and verify failures.
- [ ] Implement or adjust HTTP boundary behavior and masked responses.
- [ ] Document exact demo prompts and expected states: clarification, confirmation card, approved ticket card, and GET status.
- [ ] Run full backend and frontend verification commands.
- [ ] Review git diff --check, git diff --stat, and status without resetting unrelated changes.

## Verification Checklist

- [ ] Ticket is not written before approval.
- [ ] Approval is idempotent for the same thread and draft.
- [ ] Stale, legacy, and mismatched decisions fail with JSON 409 before SSE.
- [ ] Rejection returns to collection without retaining the old draft.
- [ ] Contact and policy values are masked in read responses and UI.
- [ ] Ticket ownership is enforced.
- [ ] Existing plan confirmation tests still pass.
- [ ] Existing frontend tests, lint, and build still pass.
- [ ] README/demo instructions describe actual behavior.

