-- 早期 V20 将重审的旧核定值错误归为申请金额。只用临时数据验证校正范围。
\set ON_ERROR_STOP on
SET search_path = pg_temp;
CREATE TEMP TABLE claims (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(), user_id bigint DEFAULT 1, status text,
    requested_amount numeric(14,2), approved_amount numeric(14,2), reviewed_at timestamptz,
    review_note text, updated_at timestamptz DEFAULT now()
);
INSERT INTO claims (status, requested_amount, reviewed_at, review_note) VALUES
    ('reviewing', 800, now(), 'old'), ('reviewing', 800, now(), 'new'),
    ('reviewing', 1200, now(), 'corrected'), ('submitted', 800, NULL, 'old-submission');
CREATE TEMP TABLE claims_before_v20 AS
    SELECT id, user_id, status, 800::numeric AS amount, reviewed_at FROM claims WHERE review_note <> 'new';
\ir ../migrations/V20__claim_amounts.sql
DO $$ BEGIN
    IF (SELECT count(*) FROM claims WHERE requested_amount IS NOT NULL) <> 4 THEN
        RAISE EXCEPTION 'The schema migration guessed the source of an existing V20 amount';
    END IF;
END $$;
\ir ../maintenance/reconcile_early_v20.sql
\ir ../maintenance/reconcile_early_v20.sql
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM claims WHERE
        (review_note='old' AND (requested_amount IS NOT NULL OR legacy_amount IS DISTINCT FROM 800)) OR
        (review_note<>'old' AND (requested_amount IS DISTINCT FROM CASE WHEN review_note='corrected' THEN 1200 ELSE 800 END OR legacy_amount IS NOT NULL))
    ) THEN RAISE EXCEPTION 'Incorrect early-V20 repair'; END IF;
END $$;
