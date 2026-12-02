# Task 1 report: persisted human handoff tickets

## Scope completed

Implemented the human handoff ticket domain and API contract from Task 1.

- Added agentService/app/modules/human_ticket/ with the SQLAlchemy model, Pydantic create/read schemas, repository, service, router, and package exports.
- Added a PostgreSQL human_handoff_tickets table in deploy/postgres/init/01-init-biz-schema.sql with a unique (thread_id, draft_id) constraint and user/thread indexes.
- Registered the router in agentService/app/main.py.
- Added focused service and HTTP regression tests in agentService/tests/test_human_ticket_service.py.

## Behavior

- HandoffTicketCreate trims required and optional text fields, rejects blank category/reason, validates phone and policy-number formats, and bounds input lengths.
- HumanTicketService.create_or_get_ticket uses the unique (thread_id, draft_id) pair for idempotent approval replay. It returns the existing ticket for the same owner and rejects a conflicting owner.
- list_tickets and get_ticket filter by user_id; foreign tickets are not returned.
- Read responses mask contact phone and policy number. The ORM representation also replaces sensitive values with [MASKED] to avoid accidental log leakage.
- HTTP routes use the existing x-user-id header convention: POST /api/v1/human-tickets, GET /api/v1/human-tickets, GET /api/v1/human-tickets/{ticket_id}.
- The create endpoint accepts thread_id and draft_id as query parameters and also tolerates them in the JSON body for the handoff confirmation integration.

## TDD and verification

1. Wrote the focused tests before implementation. The first run failed at import time with ModuleNotFoundError: No module named app.modules.human_ticket, as expected.
2. Implemented the domain and API.
3. Focused tests: .\\venv\\Scripts\\python.exe -B -m unittest tests.test_human_ticket_service -v. Result: 4 tests passed.
4. Syntax check: .\\venv\\Scripts\\python.exe -m compileall -q app tests. Result: passed.
5. Existing backend suite: .\\venv\\Scripts\\python.exe -B -m unittest discover -s tests -q. Result: 180 tests passed.
6. git diff --cached --check passed for the scoped commit.

## Commit

ea7fd93 feat: add persisted human handoff tickets

## Concerns / follow-up

- Ticket rows are intentionally created only when create_or_get_ticket is called; the LangGraph draft/approval flow in Task 2 still needs to call this service after approval.
- The API currently keeps thread_id and draft_id out of the public read schema while using them internally for idempotency. The next task should preserve the draft-id validation boundary before invoking this service.
- The schema accepts free-form non-blank categories with length validation. If the approved handoff UX later narrows categories to a fixed enum, that constraint can be added in the Task 2 collection flow without changing persistence.



## Review follow-up (2026-12-01)

Addressed the three Important review findings without changing the prior commit history:

- Replaced the direct client-data POST contract with a server-owned approval envelope: { thread_id, decision: { type: "human_handoff_confirmation", action: "approve", draft_id } }. The route delegates to ChatService.prepare_chat, so thread ownership, current interrupt, draft identity, and handoff-vs-plan workflow checks run before the stream. It consumes additional_info.handoff_ticket and then reads the owned persisted row by (thread_id, draft_id) before returning it.
- Kept HandoffTicketCreate for the graph confirmation node only; the HTTP route no longer accepts category, reason, contact, policy, or preferred-time fields from clients.
- Changed policy masking so every alphanumeric character in policy values with at most seven alphanumeric characters is concealed, including separator variants.
- Added a route-local validation error handler that removes input and ctx from every 422 item, including nested and missing-field errors, preventing raw phone/policy values from appearing in responses.
- Added agentService/tests/test_human_ticket_http.py and short-policy masking regressions.

Verification after the follow-up:

- Focused service and HTTP tests: 9 passed.
- Full backend suite: 199 passed with .\\venv\\Scripts\\python.exe -B -m unittest discover -s tests -q.
- No new commit was created; the working tree contains the reviewable follow-up changes and unrelated pre-existing changes remain untouched.

