-- 只使用本连接的临时表。用 psql -X -v ON_ERROR_STOP=1 -f 执行。
\set ON_ERROR_STOP on
SET search_path = pg_temp;
CREATE TEMP TABLE claims (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(), status text, amount numeric(14,2),
    reviewed_at timestamptz, review_note text, updated_at timestamptz DEFAULT now()
);
INSERT INTO claims (status, amount, reviewed_at, review_note) VALUES
    ('submitted', 1200, NULL, 'new'), ('approved', 800, now(), 'approved'),
    ('paid', 0, now(), 'paid'), ('reviewing', 800, now(), 'reopened'),
    ('rejected', 0, now(), 'rejected'), ('reviewing', NULL, NULL, 'empty'),
    ('submitted', 360, now(), 'edited');
CREATE TEMP TABLE original AS SELECT * FROM claims;
\ir ../migrations/V20__claim_amounts.sql
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM claims WHERE review_note = 'reopened' AND requested_amount IS NOT NULL) THEN
        RAISE EXCEPTION 'Reopened case was assigned a false requested amount';
    END IF;
    IF EXISTS (
        SELECT 1 FROM claims c JOIN original o USING (id)
        WHERE (c.status, c.reviewed_at, c.review_note, c.updated_at) IS DISTINCT FROM
              (o.status, o.reviewed_at, o.review_note, o.updated_at)
           OR c.requested_amount IS DISTINCT FROM CASE WHEN o.review_note = 'new' THEN o.amount END
           OR c.approved_amount IS DISTINCT FROM CASE WHEN o.status IN ('approved','paid') THEN o.amount END
           OR c.legacy_amount IS DISTINCT FROM CASE WHEN o.review_note IN ('reopened','rejected','edited') THEN o.amount END
    ) THEN RAISE EXCEPTION 'Incorrect legacy amount classification or metadata changes'; END IF;
END $$;
INSERT INTO claims (status, requested_amount, approved_amount, reviewed_at, review_note) VALUES
    ('reviewing', 1200, NULL, now(), 'v20-reopened'), ('paid', 1200, 800, now(), 'v20-paid');
CREATE TEMP TABLE migrated AS SELECT * FROM claims;
\ir ../migrations/V20__claim_amounts.sql
DO $$ BEGIN
    IF EXISTS ((TABLE claims EXCEPT TABLE migrated) UNION ALL (TABLE migrated EXCEPT TABLE claims))
    THEN RAISE EXCEPTION 'Replay changed migrated or native rows'; END IF;
END $$;
