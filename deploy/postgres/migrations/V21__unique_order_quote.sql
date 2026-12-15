-- 空报价和多产品历史订单不参与单产品报价占用。取消后可用同一有效报价重投。
-- 存量有冲突时不改订单、不删保单。应用端仍锁报价并阻止重复支付，核对后重跑本脚本。
DO $$
BEGIN
    CREATE UNIQUE INDEX IF NOT EXISTS uk_orders_active_quote
        ON orders (user_id, quote_ids)
        WHERE status <> 'cancelled' AND cardinality(quote_ids) = 1;
EXCEPTION WHEN unique_violation THEN
    RAISE WARNING '存在同一用户同一报价的多笔未取消订单。未建立 uk_orders_active_quote，请按迁移说明核对并重跑 V21。';
END $$;
