-- V25: 数据模型规范化与承保规则结构化入库
-- 1) 产品承保与试算约束规则表（取代 _CLAUSE_RULES 与 target_group 年龄正则硬编码）
CREATE TABLE IF NOT EXISTS product_underwriting_rules (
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

ALTER TABLE product_underwriting_rules
    ADD COLUMN IF NOT EXISTS age_min INT,
    ADD COLUMN IF NOT EXISTS age_max INT,
    ADD COLUMN IF NOT EXISTS min_days INT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS min_months INT NOT NULL DEFAULT 0;

INSERT INTO product_underwriting_rules (
    product_id, age_min, age_max, min_days, min_months,
    amounts, periods, payments, deductible,
    match_payment, health_required, guardian_required, amount_label
)
VALUES
(1, 0, 17, 0, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(2, 0, 35, 28, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(3, 18, 59, 0, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(4, 1, 55, 0, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(5, 1, 70, 0, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(6, 0, 70, 30, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(7, 0, 57, 30, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(8, 0, 68, 5, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(9, 0, 70, 0, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(10, 18, 50, 0, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(11, 18, 50, 0, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(12, 3, 24, 0, 0, '[]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(13, 0, 50, 28, 0, '[500000]'::jsonb, '["lifetime"]'::jsonb, '["10y", "20y", "30y"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(14, 0, 17, 28, 0, '[300000, 500000, 800000]'::jsonb, '["to_30"]'::jsonb, '["10y", "20y"]'::jsonb, NULL, FALSE, TRUE, TRUE, NULL),
(15, 18, 55, 0, 0, '[400000]'::jsonb, '["lifetime"]'::jsonb, '["15y", "20y", "30y"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(16, 0, 70, 30, 0, '[3000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 10000, FALSE, TRUE, FALSE, NULL),
(17, 0, 65, 30, 0, '[8000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 0, FALSE, TRUE, FALSE, '住院医疗保额'),
(18, 18, 70, 0, 0, '[20000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 100, FALSE, TRUE, FALSE, '门急诊医疗保额'),
(19, 0, 60, 30, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '["3y", "5y", "10y"]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(20, 18, 60, 0, 0, '[500000, 1000000]'::jsonb, '["20y", "30y", "to_60", "to_70"]'::jsonb, '["20y", "30y", "to_60", "to_70"]'::jsonb, NULL, TRUE, TRUE, FALSE, NULL),
(21, 0, 65, 30, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(22, 18, 50, 0, 0, '[1000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(23, 50, 80, 0, 0, '[200000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, FALSE, FALSE, NULL),
(24, 0, 75, 30, 0, '[5000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, '航空意外保额'),
(25, 0, 70, 30, 0, '[3000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 10000, FALSE, FALSE, FALSE, NULL),
(26, 0, 65, 30, 0, '[8000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 0, FALSE, TRUE, FALSE, NULL),
(27, 18, 70, 0, 0, '[2000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 5000, FALSE, TRUE, FALSE, NULL),
(28, 0, 60, 28, 0, '[20000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 100, FALSE, TRUE, FALSE, '门急诊医疗保额'),
(29, 0, 80, 28, 0, '[4000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 0, FALSE, TRUE, FALSE, '防癌医疗保额'),
(30, 0, 70, 30, 0, '[2000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 0, FALSE, TRUE, FALSE, '院外特药保额'),
(31, 0, 55, 28, 0, '[4000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 10000, FALSE, TRUE, FALSE, NULL),
(32, 0, 17, 28, 0, '[500000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 0, FALSE, TRUE, FALSE, '住院医疗保额'),
(33, 60, 80, 0, 0, '[2000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, 20000, FALSE, TRUE, FALSE, NULL),
(34, 18, 60, 0, 0, '[500000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(35, 55, 85, 0, 0, '[200000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, FALSE, FALSE, NULL),
(36, 0, 75, 30, 0, '[8000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, '航空意外保额'),
(37, 0, 17, 28, 0, '[200000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, '意外伤残保额（身故另有限额）'),
(38, 0, 80, 30, 0, '[1000000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(39, 18, 55, 0, 0, '[600000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(40, 18, 70, 0, 0, '[300000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(41, 0, 55, 28, 0, '[600000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(42, 0, 17, 28, 0, '[500000]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(43, 18, 50, 0, 0, '[750000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(44, 0, 60, 28, 0, '[400000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(45, 50, 75, 0, 0, '[300000]'::jsonb, '[]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(46, 0, 65, 30, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(47, 18, 60, 0, 0, '[500000, 1000000, 1500000]'::jsonb, '["20y", "30y"]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL),
(48, 0, 60, 30, 0, '[]'::jsonb, '["lifetime"]'::jsonb, '[]'::jsonb, NULL, FALSE, TRUE, FALSE, NULL)
ON CONFLICT (product_id) DO UPDATE
SET age_min = EXCLUDED.age_min,
    age_max = EXCLUDED.age_max,
    min_days = EXCLUDED.min_days,
    min_months = EXCLUDED.min_months,
    amounts = EXCLUDED.amounts,
    periods = EXCLUDED.periods,
    payments = EXCLUDED.payments,
    deductible = EXCLUDED.deductible,
    match_payment = EXCLUDED.match_payment,
    health_required = EXCLUDED.health_required,
    guardian_required = EXCLUDED.guardian_required,
    amount_label = EXCLUDED.amount_label,
    updated_at = CURRENT_TIMESTAMP;

-- 2) 规范化 orders 显式关联列（保留 quote_ids 与 JSONB 快照用于兼容与审计）
ALTER TABLE orders
    ADD COLUMN IF NOT EXISTS quote_id UUID REFERENCES premium_quotes(id),
    ADD COLUMN IF NOT EXISTS plan_id UUID REFERENCES insurance_plans(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS plan_item_id UUID REFERENCES insurance_plan_items(id) ON DELETE SET NULL;

CREATE INDEX IF NOT EXISTS idx_orders_quote_id ON orders(quote_id) WHERE quote_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_orders_plan_item_status ON orders(plan_item_id, status) WHERE plan_item_id IS NOT NULL;

DO $$
DECLARE
    uuid_pattern CONSTANT TEXT := '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$';
BEGIN
    IF to_regclass('premium_quotes') IS NOT NULL THEN
        UPDATE orders o
        SET quote_id = o.quote_ids[1]
        WHERE o.quote_id IS NULL
          AND cardinality(o.quote_ids) = 1
          AND EXISTS (SELECT 1 FROM premium_quotes q WHERE q.id = o.quote_ids[1]);
    END IF;

    IF to_regclass('insurance_plans') IS NOT NULL AND to_regclass('insurance_plan_items') IS NOT NULL THEN
        WITH parsed AS (
            SELECT
                o.id,
                NULLIF(o.items->0->>'plan_id', '') AS item_plan_raw,
                NULLIF(o.recommendation_snapshot->>'plan_id', '') AS snap_plan_raw,
                NULLIF(o.items->0->>'plan_item_id', '') AS item_id_raw,
                NULLIF(o.recommendation_snapshot->>'plan_item_id', '') AS snap_item_raw
            FROM orders o
            WHERE (o.plan_id IS NULL OR o.plan_item_id IS NULL)
              AND jsonb_typeof(o.items) = 'array'
              AND jsonb_array_length(o.items) = 1
        ),
        resolved AS (
            SELECT
                p.id,
                CASE
                    WHEN COALESCE(p.item_plan_raw, p.snap_plan_raw) ~ uuid_pattern
                     AND (p.item_plan_raw IS NULL OR p.snap_plan_raw IS NULL OR lower(p.item_plan_raw) = lower(p.snap_plan_raw))
                    THEN COALESCE(p.item_plan_raw, p.snap_plan_raw)::uuid
                END AS resolved_plan_id,
                CASE
                    WHEN COALESCE(p.item_id_raw, p.snap_item_raw) ~ uuid_pattern
                     AND (p.item_id_raw IS NULL OR p.snap_item_raw IS NULL OR lower(p.item_id_raw) = lower(p.snap_item_raw))
                    THEN COALESCE(p.item_id_raw, p.snap_item_raw)::uuid
                END AS resolved_item_id
            FROM parsed p
        )
        UPDATE orders o
        SET plan_id = CASE
                WHEN o.plan_id IS NULL AND EXISTS (SELECT 1 FROM insurance_plans ip WHERE ip.id = r.resolved_plan_id)
                THEN r.resolved_plan_id
                ELSE o.plan_id
            END,
            plan_item_id = CASE
                WHEN o.plan_item_id IS NULL AND EXISTS (SELECT 1 FROM insurance_plan_items ipi WHERE ipi.id = r.resolved_item_id)
                THEN r.resolved_item_id
                ELSE o.plan_item_id
            END
        FROM resolved r
        WHERE o.id = r.id;
    END IF;
END $$;

DO $$
BEGIN
    CREATE UNIQUE INDEX IF NOT EXISTS uk_orders_active_quote_v2
        ON orders (user_id, quote_id)
        WHERE status <> 'cancelled' AND quote_id IS NOT NULL;
EXCEPTION WHEN unique_violation THEN
    RAISE EXCEPTION '存在同一用户同一报价的多笔未取消订单，无法建立 uk_orders_active_quote_v2；请先核对并清理重复有效订单后重跑 V25。';
END $$;

-- 3) 补齐跨实体外键约束（存在无效历史数据时报错阻断，禁止带病跳过）
DO $$
BEGIN
    IF to_regclass('chat_threads') IS NOT NULL AND to_regclass('users') IS NOT NULL THEN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = to_regclass('chat_threads')
              AND confrelid = to_regclass('users')
              AND contype = 'f'
        ) THEN
            IF EXISTS (SELECT 1 FROM chat_threads ct LEFT JOIN users u ON u.id = ct.user_id WHERE u.id IS NULL) THEN
                RAISE EXCEPTION 'chat_threads 存在无效 user_id，无法建立外键 fk_chat_threads_user_id；请先清理孤儿会话数据。';
            END IF;
            ALTER TABLE chat_threads
                ADD CONSTRAINT fk_chat_threads_user_id
                FOREIGN KEY (user_id) REFERENCES users(id);
        END IF;
    END IF;

    IF to_regclass('parent_chunks') IS NOT NULL AND to_regclass('products') IS NOT NULL THEN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint
            WHERE conrelid = to_regclass('parent_chunks')
              AND confrelid = to_regclass('products')
              AND contype = 'f'
        ) THEN
            IF EXISTS (SELECT 1 FROM parent_chunks pc LEFT JOIN products p ON p.id = pc.product_id WHERE p.id IS NULL) THEN
                RAISE EXCEPTION 'parent_chunks 存在无效 product_id，无法建立外键 fk_parent_chunks_product_id；请先清理无效条款分块数据。';
            END IF;
            ALTER TABLE parent_chunks
                ADD CONSTRAINT fk_parent_chunks_product_id
                FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE;
        END IF;
    END IF;
END $$;

-- 4) 迁移后完整性硬校验（任意关键结构或种子缺失即阻断）
DO $$
DECLARE
    rule_count INT;
    aged_count INT;
BEGIN
    SELECT count(*),
           count(*) FILTER (WHERE age_min IS NOT NULL AND age_max IS NOT NULL)
    INTO rule_count, aged_count
    FROM product_underwriting_rules
    WHERE product_id BETWEEN 1 AND 48;

    IF rule_count <> 48 OR aged_count <> 48 THEN
        RAISE EXCEPTION 'product_underwriting_rules 校验失败：预期 1..48 均具备结构化年龄规则，实际 rule_count=%, aged_count=%', rule_count, aged_count;
    END IF;

    IF to_regclass('uk_orders_active_quote_v2') IS NULL THEN
        RAISE EXCEPTION '缺失关键唯一索引 uk_orders_active_quote_v2';
    END IF;

    IF to_regclass('idx_orders_quote_id') IS NULL
       OR to_regclass('idx_orders_plan_item_status') IS NULL THEN
        RAISE EXCEPTION 'orders 规范化索引 idx_orders_quote_id / idx_orders_plan_item_status 创建不完整';
    END IF;

    IF to_regclass('chat_threads') IS NOT NULL AND to_regclass('users') IS NOT NULL
       AND NOT EXISTS (
           SELECT 1 FROM pg_constraint
           WHERE conrelid = to_regclass('chat_threads')
             AND confrelid = to_regclass('users')
             AND contype = 'f'
       ) THEN
        RAISE EXCEPTION '缺失外键约束 chat_threads -> users';
    END IF;

    IF to_regclass('parent_chunks') IS NOT NULL AND to_regclass('products') IS NOT NULL
       AND NOT EXISTS (
           SELECT 1 FROM pg_constraint
           WHERE conrelid = to_regclass('parent_chunks')
             AND confrelid = to_regclass('products')
             AND contype = 'f'
       ) THEN
        RAISE EXCEPTION '缺失外键约束 parent_chunks -> products';
    END IF;
END $$;
