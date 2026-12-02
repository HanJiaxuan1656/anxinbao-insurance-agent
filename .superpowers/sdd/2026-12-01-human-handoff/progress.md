# SDD ledger — plan: docs/superpowers/plans/2026-12-01-human-handoff.md

## Preflight conflict scan

| Scope | Shared files/interfaces | Finding | Ruling |
|---|---|---|---|
| Task 1 ↔ Task 2 | human_ticket service/model; draft_id; router | Task 2 consumes Task 1 service and schemas; no contradiction. | Implement Task 1 first. |
| Task 2 ↔ Task 3 | interrupt payload; decision actions; additional_info handoff_ticket | Frontend consumes Task 2 payload; plan compatibility is required. | Keep a discriminated handoff type and preserve plan payload. |
| Task 2 ↔ Task 4 | stale decision behavior; HTTP errors | Task 4 validates Task 2 behavior at HTTP boundary. | Keep JSON 409 before SSE. |
| Task 1 self-check | service tests vs model/API files | Tests require async repository-backed service and masked response. | Implement exact interfaces in plan. |
| Task 2 self-check | tool/node tests vs state/router | Draft is server-owned and approval is the only write path. | No pre-approval database writes. |
| Task 3 self-check | frontend types vs existing plan decision | Shared stream payload must not change existing plan behavior. | Add discriminated types, avoid broad refactor. |
| Task 4 self-check | docs/tests vs actual route | Documentation must reflect real implementation; unsupported claim download must be fixed or removed. | Verify final route and update docs. |

## Rulings

- Ruling: work in the current checkout instead of a new worktree — the user approved implementation and the checkout already contains unrelated uncommitted changes that must be preserved; cost if wrong: feature diff is mixed with existing local work and needs careful review.
- Ruling: human-ticket idempotency is scoped to a business commit followed by checkpoint/node replay for the same `(thread_id, draft_id)`; a confirmation already consumed by the checkpoint remains stale and returns JSON 409. Clients may need to refresh the session or query ticket status after a completed response; this prevents treating an old confirmation card as an active retry.

Task 1 review ruling: active-checkpoint idempotency is satisfied by the unique (thread_id, draft_id) service path; a retry after business commit but before checkpoint persistence re-enters the same current interrupt and returns the existing ticket. Once the checkpoint has consumed the interrupt, the same old decision is stale and correctly returns JSON 409; docs must describe these as separate cases. Cost if wrong: a client retry after a fully completed response would need to refresh status instead of receiving the prior ticket directly.
