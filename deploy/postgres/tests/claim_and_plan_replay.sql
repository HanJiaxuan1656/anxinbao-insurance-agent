\set ON_ERROR_STOP on
SET search_path = pg_temp;
CREATE TEMP TABLE claims (user_id bigint NOT NULL);
CREATE TEMP TABLE insurance_plan_confirmations (thread_id uuid, draft_id uuid, plan_id uuid);
INSERT INTO claims VALUES (1), (1);
INSERT INTO insurance_plan_confirmations VALUES (gen_random_uuid(), gen_random_uuid(), gen_random_uuid());

\ir ../migrations/V22__claim_request.sql
\ir ../migrations/V23__plan_change_receipts.sql
\ir ../migrations/V22__claim_request.sql
\ir ../migrations/V23__plan_change_receipts.sql

DO $$
DECLARE request_id uuid := gen_random_uuid();
BEGIN
    IF (SELECT count(*) FROM claims WHERE client_request_id IS NULL AND request_fingerprint IS NULL) <> 2
        OR (SELECT count(*) FROM insurance_plan_confirmations WHERE change_fingerprint IS NULL AND plan_id IS NOT NULL) <> 1
    THEN RAISE EXCEPTION 'Legacy records changed'; END IF;
    INSERT INTO claims (user_id, client_request_id) VALUES (1, request_id), (2, request_id);
    BEGIN
        INSERT INTO claims (user_id, client_request_id) VALUES (1, request_id);
        RAISE EXCEPTION 'Duplicate user request accepted';
    EXCEPTION WHEN unique_violation THEN NULL; END;
END $$;
