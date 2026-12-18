-- 本连接使用独立临时表，覆盖 V26 结构化职业/期限规则、用户角色与审计表迁移幂等校验。
\set ON_ERROR_STOP on
SET search_path = pg_temp;

CREATE TEMP TABLE users (
    id BIGINT PRIMARY KEY,
    username VARCHAR(80) NOT NULL UNIQUE
);
CREATE TEMP TABLE products (id BIGINT PRIMARY KEY);
CREATE TEMP TABLE product_underwriting_rules (
    product_id BIGINT PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
    age_min INT,
    age_max INT,
    min_days INT NOT NULL DEFAULT 0,
    min_months INT NOT NULL DEFAULT 0,
    amounts JSONB NOT NULL DEFAULT '[]'::jsonb,
    periods JSONB NOT NULL DEFAULT '[]'::jsonb,
    payments JSONB NOT NULL DEFAULT '[]'::jsonb,
    deductible INT,
    match_payment BOOLEAN NOT NULL DEFAULT FALSE,
    health_required BOOLEAN NOT NULL DEFAULT TRUE,
    guardian_required BOOLEAN NOT NULL DEFAULT FALSE,
    amount_label VARCHAR(120),
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP
);

INSERT INTO users (id, username) VALUES (1, 'demo');
INSERT INTO products SELECT generate_series(1, 48);
INSERT INTO product_underwriting_rules (product_id, age_min, age_max)
SELECT id, 18, 60 FROM products;

\ir ../migrations/V26__normalize_rules_and_audit.sql
\ir ../migrations/V26__normalize_rules_and_audit.sql

DO $$
DECLARE
    cnt INT;
    p12_occ JSONB;
    p7_periods JSONB;
    u_role TEXT;
BEGIN
    SELECT count(*) INTO cnt
    FROM product_underwriting_rules
    WHERE product_id BETWEEN 1 AND 48
      AND occupation_options IS NOT NULL
      AND jsonb_array_length(periods) > 0;
    IF cnt <> 48 THEN
        RAISE EXCEPTION 'Expected 48 complete V26 rules, got %', cnt;
    END IF;

    SELECT occupation_options INTO p12_occ FROM product_underwriting_rules WHERE product_id = 12;
    IF p12_occ <> '["1-4", "5-6"]'::jsonb THEN
        RAISE EXCEPTION 'Product 12 occupation_options mismatch: %', p12_occ;
    END IF;

    SELECT periods INTO p7_periods FROM product_underwriting_rules WHERE product_id = 7;
    IF p7_periods <> '["lifetime"]'::jsonb THEN
        RAISE EXCEPTION 'Product 7 periods mismatch: %', p7_periods;
    END IF;

    SELECT role INTO u_role FROM users WHERE id = 1;
    IF u_role <> 'user' THEN
        RAISE EXCEPTION 'Default user role mismatch: %', u_role;
    END IF;

    INSERT INTO agent_audit_logs (
        id, entity_type, entity_id, action, operator_type, operator_id, operator_name
    ) VALUES (
        '11111111-1111-4111-8111-111111111111'::uuid,
        'claim',
        '22222222-2222-4222-8222-222222222222'::uuid,
        'review_claim',
        'user_role',
        1,
        'demo'
    );
END $$;
