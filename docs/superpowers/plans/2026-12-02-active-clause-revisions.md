# Active clause revision implementation plan

**Goal:** Invalidate evidence and pending plan confirmations whenever a complete replacement clause revision becomes active, even if a cited historical paragraph is unchanged.

**Architecture:** Keep the existing three-agent workflow. PostgreSQL owns immutable clause revisions and each product's active revision pointer. Prepare immutable parents and verify their new Milvus vectors before atomically publishing the pointer. Search Milvus using active parent IDs, preserving the current collection schema. Reuse and approval require the exact active revision; final verification holds product read locks in the save transaction.

**Authorized scope:** Continue the previously identified highest-priority optimization. Preserve the current dirty checkout, unrelated human-ticket/frontend/evaluation work, historical parent snapshots, and user data. No commits, deployment, production migration, external model calls or changes to running user services.

## Tasks

- [x] Add regression tests for unchanged historical chunks becoming stale after publication, failed publication preserving old availability, and retrieval excluding prepared/retired parents.
- [x] Add ClauseRevision, product active pointer and parent revision association. Supply an idempotent V17 upgrade and matching fresh initialization; leave legacy rows untrusted until reingestion instead of guessing their revision.
- [x] Split ingestion into prepare, validated vector write, atomic publication and best-effort old-vector cleanup. Failures before publication must never remove old vectors.
- [x] Filter all four retrieval modes to active parents and recheck activity after vector retrieval.
- [x] Carry revision IDs through evidence/cache and sealed approvals. Reject missing/stale revision evidence and recheck under product locks in the final saving transaction.
- [x] Migrate offline fixtures without bypassing the production guards; review the implementation independently and verify backend, frontend and SQL whitespace.
- [x] If a disposable local PostgreSQL is available, apply migrations twice and exercise real transaction/ownership/locking behavior there; never use configured business database credentials.

## Acceptance and limits

- Publishing a new revision invalidates the old card, including a byte-identical cited paragraph.
- Failed or interrupted preparation cannot replace the active revision; stale/new orphan vectors remain invisible to retrieval.
- Publication and final confirmation saving serialize on the product row.
- Legacy parents are retained but cannot be promoted from timestamps or text alone. Existing knowledge must be reingested after the migration.
- File and optimized-content hashes identify the imported revision; this work does not claim PDF page/span provenance or eliminate semantic errors in model-normalized text.
- Total request budgets and long-conversation task context remain separate later work.

## Verified outcome (2026-12-02)

- Backend: 422 tests passed together, including 11 opt-in real PostgreSQL tests in a disposable loopback cluster and private schemas. The default run before a concurrent test appeared also passed with those 11 database tests explicitly skipped.
- A concurrently added `tests/test_agent_evaluation.py` first imported a missing module. After its implementation appeared, another full discovery ran 429 tests and found 3 failures plus 3 errors, all in that ongoing evaluation module (including a deliberately failing sample collected by discovery). The 422-test run explicitly excluded only that unfinished module and retained every existing test and every revision test. Its files were not changed by this task; the whole working tree is therefore not claimed fully green.
- Frontend: 38 tests, lint and production build passed; the pre-existing large vendor chunk warning remains.
- Independent SQL verification: 27 checks passed for fresh initialization versus upgrade, repeated migrations, legacy preservation, ownership foreign keys, count checks and published-pointer preservation.
- Independent review reproduced and repaired a file-change-during-vectorization gap. A failing regression now verifies the final source hash before publication. Total vector counts and per-parent counts are both checked with Strong consistency.
- Real PostgreSQL locking verified both directions: a save lock blocks publication until commit; a verifier waiting on publication reads the new revision and rejects old evidence after the publisher commits.
- Syntax and whitespace checks passed. No configured business database migration, real model/Milvus calls, deployment, user-service restart or commit was performed.
- The disposable PostgreSQL cluster was stopped after verification. Automated safety review rejected recursive removal of its temporary directory, so the stopped test data remains in the system temporary folder.
