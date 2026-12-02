# Grounded multi-agent collaboration implementation plan

**Goal:** Extend the existing three-agent insurance workflow with sourced per-person facts, claim-level evidence and review provenance, deterministic budget checks, and conservative evidence reuse.

**Architecture:** Keep the advisor, read-only researcher, read-only reviewer and parent confirmation boundary. Treat model-produced facts and citations as untrusted inputs: validate quotations against real user messages/tool results; retain immutable versions; independently review each selected claim. Reuse only source snapshots revalidated against current database chunks, never review approvals.

**Authorized scope:** The user approved the four improvement directions in the preceding conversation. Work in the current checkout because the existing implementation and unrelated work are uncommitted there; preserve all unrelated edits. Do not commit, deploy, migrate the database or call external model providers.

## Deliverables

- [x] Add a typed, sourced fact ledger with separate subjects, explicit corrections, unresolved conflicts, stable IDs and a deterministic confirmed-budget lookup. Never infer unknown health/underwriting facts.
- [x] Add exact evidence excerpts, stable server-assigned claim IDs and explicit proposal-to-claim links. Validate selected claims and every reviewer citation, merge actual reviewer retrieval into the sealed evidence, and bind the review report to the approval.
- [x] Integrate the fact ledger into UserCase and checkpoint state; reject conflicted facts and budget overruns before review, and recheck them before confirmation/save.
- [x] Keep bounded previous evidence separately from draft/review state. For a new research task, revalidate selected old chunks by ID and content hash, pass only verified sources to the researcher, and still require fresh candidate selection plus independent review. Changed/deleted chunks and unversioned legacy sources are never reused.
- [x] Update advisor/researcher/reviewer prompts and real graph fixtures. Add tests for per-person conflicts/corrections, quote spoofing, claim coverage, reviewer-source forgery, sealed report tampering, budget changes and changed-source invalidation.
- [x] Run all backend tests, frontend tests/lint/build and whitespace checks; review the new integration independently; update workflow documentation with verified behavior and limits.

## Implementation order

1. In parallel, implement isolated fact-ledger and evidence-validation modules and their failing-then-passing tests.
2. Integrate contracts, graph state, cooperation tools, budget validation and database-backed source reuse.
3. Migrate real workflow tests to submit grounded excerpts and per-claim reviews; exercise repair/reject/confirm behavior without bypassing real guards.
4. Review security and state/version boundaries, repair findings, rerun the relevant full checks, and document the result.

## Limits

Exact excerpt and source identity checks prove provenance, not semantic entailment. Claim support and completeness remain explicit reviewer judgments. Chunk content fingerprints do not establish a complete PDF/corpus revision or guarantee current underwriting/individual pricing. Fact extraction uses the existing advisor and retains original user statements for independent checking.

## Verified outcome (2026-12-02)

- Full backend discovery: 386 tests passed.
- Frontend: 38 tests passed; lint and production build passed. The existing large vendor-chunk warning remains nonblocking.
- Whitespace validation passed. Independent review findings were reproduced and repaired, then independently rechecked: duplicate subject identity cannot revive a superseded budget; complete health assertions preserve negation/qualifiers; omitted newer explicit numeric budgets return to the advisor instead of using the old cap.
- Actual three-agent graphs still exercise research, independent review, reject/correct, confirmation replay and one-time save. New integration also covers reviewer-source merging, empty/forged PASS rejection, database source changes after a card, revalidated source reuse with fresh candidate selection, and temporary fact input without checkpoint-history rewriting.
- All checks were local/offline with substitute model/service dependencies; no real model provider, business database or Milvus requests, deployment or commit was performed by this task.
