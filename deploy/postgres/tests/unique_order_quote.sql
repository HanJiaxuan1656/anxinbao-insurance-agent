-- 本连接使用独立临时表，覆盖旧重复订单的保留、取消和恢复唯一约束。
\set ON_ERROR_STOP on
SET search_path = pg_temp;
CREATE TEMP TABLE orders (id int PRIMARY KEY, user_id bigint, quote_ids uuid[], status text);
INSERT INTO orders VALUES
 (1, 1, ARRAY['90000000-0000-0000-0000-000000000001'::uuid], 'pending_payment'),
 (2, 1, ARRAY['90000000-0000-0000-0000-000000000001'::uuid], 'pending_payment'),
 (3, 1, '{}', 'completed'), (4, 1, '{}', 'completed');
\ir ../migrations/V21__unique_order_quote.sql
DO $$ BEGIN
    IF (SELECT count(*) FROM orders WHERE status='pending_payment') <> 2 THEN
        RAISE EXCEPTION 'Migration unexpectedly changed legacy orders';
    END IF;
END $$;
UPDATE orders SET status='cancelled' WHERE id=2;
\ir ../migrations/V21__unique_order_quote.sql
\ir ../migrations/V21__unique_order_quote.sql
DO $$ BEGIN
    BEGIN
        INSERT INTO orders SELECT 5, user_id, quote_ids, 'pending_payment' FROM orders WHERE id=1;
        RAISE EXCEPTION 'Duplicate pending checkout accepted';
    EXCEPTION WHEN unique_violation THEN NULL; END;
    UPDATE orders SET status='cancelled' WHERE id=1;
    INSERT INTO orders SELECT 6, user_id, quote_ids, 'completed' FROM orders WHERE id=1;
    INSERT INTO orders SELECT 7, 2, quote_ids, 'pending_payment' FROM orders WHERE id=1;
    BEGIN
        INSERT INTO orders SELECT 8, user_id, quote_ids, 'pending_payment' FROM orders WHERE id=1;
        RAISE EXCEPTION 'Completed quote was reused';
    EXCEPTION WHEN unique_violation THEN NULL; END;
END $$;
