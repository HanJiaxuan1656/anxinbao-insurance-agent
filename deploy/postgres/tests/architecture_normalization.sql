-- 本连接使用独立临时表，覆盖 V25 规则表写入、订单规范化外键列回填与唯一约束校验。
\set ON_ERROR_STOP on
SET search_path = pg_temp;

CREATE TEMP TABLE users (id BIGINT PRIMARY KEY);
CREATE TEMP TABLE products (id BIGINT PRIMARY KEY);
CREATE TEMP TABLE premium_quotes (id UUID PRIMARY KEY);
CREATE TEMP TABLE insurance_plans (id UUID PRIMARY KEY);
CREATE TEMP TABLE insurance_plan_items (id UUID PRIMARY KEY, plan_id UUID REFERENCES insurance_plans(id));
CREATE TEMP TABLE chat_threads (id UUID PRIMARY KEY, user_id BIGINT NOT NULL);
CREATE TEMP TABLE parent_chunks (id UUID PRIMARY KEY, product_id BIGINT NOT NULL);
CREATE TEMP TABLE orders (
    id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL,
    items JSONB NOT NULL,
    quote_ids UUID[] NOT NULL DEFAULT '{}',
    recommendation_snapshot JSONB,
    status VARCHAR(30) NOT NULL
);

INSERT INTO users VALUES (6);
INSERT INTO products SELECT generate_series(1, 48);
INSERT INTO premium_quotes VALUES ('78155831-35c7-421d-acd2-db6153f92f77'::uuid);
INSERT INTO insurance_plans VALUES ('62f64f2a-ebff-4a9a-82d3-d536cb45da6f'::uuid);
INSERT INTO insurance_plan_items VALUES (
    '32bbb872-d2eb-4df0-83b9-27150c3281ae'::uuid,
    '62f64f2a-ebff-4a9a-82d3-d536cb45da6f'::uuid
);
INSERT INTO orders (id, user_id, items, quote_ids, recommendation_snapshot, status) VALUES (
    '6ff2b1eb-57f6-4334-a350-e9b88bf49dc9'::uuid,
    6,
    '[{"product_id": 4, "plan_id": "62f64f2a-ebff-4a9a-82d3-d536cb45da6f", "plan_item_id": "32bbb872-d2eb-4df0-83b9-27150c3281ae"}]'::jsonb,
    ARRAY['78155831-35c7-421d-acd2-db6153f92f77'::uuid],
    '{"plan_id": "62f64f2a-ebff-4a9a-82d3-d536cb45da6f", "plan_item_id": "32bbb872-d2eb-4df0-83b9-27150c3281ae"}'::jsonb,
    'completed'
);

\ir ../migrations/V25__architecture_normalization.sql
\ir ../migrations/V25__architecture_normalization.sql

DO $$
DECLARE
    matched_rules INT;
    aged_rules INT;
    p2_rule RECORD;
    p14_rule RECORD;
    ord RECORD;
    failed_on_duplicate BOOLEAN := FALSE;
BEGIN
    SELECT count(*),
           count(*) FILTER (WHERE age_min IS NOT NULL AND age_max IS NOT NULL)
    INTO matched_rules, aged_rules
    FROM product_underwriting_rules
    WHERE product_id BETWEEN 1 AND 48;

    IF matched_rules <> 48 OR aged_rules <> 48 THEN
        RAISE EXCEPTION 'Expected 48 structured product_underwriting_rules rows, got rules=%, aged=%', matched_rules, aged_rules;
    END IF;

    SELECT age_min, age_max, min_days INTO p2_rule FROM product_underwriting_rules WHERE product_id = 2;
    IF p2_rule.age_min <> 0 OR p2_rule.age_max <> 35 OR p2_rule.min_days <> 28 THEN
        RAISE EXCEPTION 'Product 2 age rule mismatch: %', p2_rule;
    END IF;

    SELECT age_min, age_max, guardian_required INTO p14_rule FROM product_underwriting_rules WHERE product_id = 14;
    IF p14_rule.age_min <> 0 OR p14_rule.age_max <> 17 OR NOT p14_rule.guardian_required THEN
        RAISE EXCEPTION 'Product 14 rule mismatch: %', p14_rule;
    END IF;

    SELECT quote_id, plan_id, plan_item_id INTO ord FROM orders WHERE id = '6ff2b1eb-57f6-4334-a350-e9b88bf49dc9'::uuid;
    IF ord.quote_id <> '78155831-35c7-421d-acd2-db6153f92f77'::uuid
       OR ord.plan_id <> '62f64f2a-ebff-4a9a-82d3-d536cb45da6f'::uuid
       OR ord.plan_item_id <> '32bbb872-d2eb-4df0-83b9-27150c3281ae'::uuid THEN
        RAISE EXCEPTION 'Order foreign key backfill mismatch: %', ord;
    END IF;

    -- 确认 uk_orders_active_quote_v2 真实生效：同一用户同报价第 2 笔非取消订单必须拒绝
    BEGIN
        INSERT INTO orders (id, user_id, items, quote_ids, quote_id, status) VALUES (
            'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'::uuid,
            6,
            '[{"product_id": 4}]'::jsonb,
            ARRAY['78155831-35c7-421d-acd2-db6153f92f77'::uuid],
            '78155831-35c7-421d-acd2-db6153f92f77'::uuid,
            'pending_payment'
        );
    EXCEPTION WHEN unique_violation THEN
        failed_on_duplicate := TRUE;
    END;
    IF NOT failed_on_duplicate THEN
        RAISE EXCEPTION 'uk_orders_active_quote_v2 did not reject duplicate active quote order';
    END IF;
END $$;
