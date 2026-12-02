# PDF original provenance implementation

**Goal:** Bind every actionable clause quotation to exact text extracted from one physical page of an immutable, hash-addressed PDF. Keep the advisor, researcher and independent reviewer workflow and the existing active-revision publication protocol.

**Design:** Snapshot the same PDF bytes, reject encrypted/empty/warning-producing extraction, archive by SHA-256, and use one physical page per parent. Child vectors are split only inside that original page. Model-normalized Markdown is not an authoritative quotation source and is not used by the new ingestion path. Existing auxiliary parsing helpers remain separate. Source identity includes PDF SHA-256, one-based physical page, page-text SHA-256, provenance protocol and extractor version. No fuzzy matching or footer-derived page numbers.

**Scope:** Preserve unrelated dirty changes and historical rows; no commits, deployment, business database migration, real model/Milvus calls or user-service restarts. Historical rows remain unverified until reingestion.

## Work

- [x] Inspect actual PDF/SDK behavior and verify all 10 PDFs (331 physical pages) with the required font dependency.
- [x] Add immutable archive/extraction helpers and hash-only PDF serving route with negative tests.
- [x] Add nullable provenance columns, fail-closed current-source/publication checks, V18 upgrade and matching fresh initialization.
- [x] Ingest original physical pages while preserving prepare/vector validation/CAS publication and final source-hash checks.
- [x] Preserve exact original text and complete identity through tools, findings, review, cache, sealed approval and final source verification.
- [x] Display original plain text, physical page and a same-origin original-PDF link; label legacy history as unverified.
- [x] Extend offline and real disposable PostgreSQL acceptance tests; independent review; backend/frontend regression.
- [x] Document upgrade, reingestion and extraction limits.

## Acceptance

Quoted text must be a contiguous exact substring of the original page, never merely auxiliary retrieval text. Wrong file/page/hash, legacy identity, stale revision, missing/corrupt archive and unverified reviewer support must fail closed. A failed ingestion preserves the old active revision. Original extraction identifies text provenance; it does not certify PDF table semantics or insurance suitability.

## Verified outcome (2026-12-02)

- Full backend discovery: 502 tests, 501 passed and 1 Windows directory-symlink privilege skip. This run included all 19 real PostgreSQL acceptance tests in a dedicated loopback instance; no test module was excluded.
- PostgreSQL acceptance covered repeated V18 upgrade on actual legacy-shape rows, preserved content/pointers, fresh-init constraint equivalence, invalid/duplicate page identities, missing/corrupt archives, manifest rejection, and the existing publication/save transaction locks. Private test schemas were removed and the dedicated instance was stopped.
- Frontend: 42 tests passed; lint and production build passed. Existing vendor chunk-size warning remains. Browser checks at 1365x900 and 390x844 used intercepted local fixture data and verified literal text, PDF URL, legacy labels, width and console behavior.
- Root independently re-extracted all 10 local PDFs / 331 physical pages with the actual helper, checking archive bytes, consecutive physical numbering and every page-text hash; no extraction warning was emitted. No model, MinerU, Embedding or Milvus call was made.
- Independent integration review found two archive availability windows. Both received failing regressions and fixes: verify the archive immediately before publication, and verify/deduplicate archive hashes before ordinary question sources reach the model or citation events.
- An unrelated newly added answer-evaluation module blocked full discovery with one malformed f-string. Only that syntax line was repaired; its 11 tests then passed and it remained included in full discovery.
- No commit, deployment, application-database migration or user-service restart was performed. Applying V18 (after V17 where needed), reingesting original PDFs and restarting the updated backend remain deployment steps.
