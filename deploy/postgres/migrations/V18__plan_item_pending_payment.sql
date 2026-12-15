-- ==== V18__plan_item_pending_payment.sql ====
-- 升级前暂停方案与订单写入。只修复可核对的待支付关联，不改写订单或签发保单。
BEGIN;

ALTER TABLE insurance_plan_items DROP CONSTRAINT IF EXISTS chk_insurance_plan_items_status;
ALTER TABLE insurance_plan_items ADD CONSTRAINT chk_insurance_plan_items_status
    CHECK (status IN ('uninsured', 'applying', 'insured'));
COMMENT ON COLUMN insurance_plan_items.status IS '方案项投保状态，applying 表示已有待支付订单';

-- 至少一份记录须有完整关联，另一份若有编号也必须一致。损坏或冲突的订单由运行时保护，
-- 不在升级时猜测应改写哪条明细，也不将未验证的 JSON 文本强制转换为 UUID。
WITH pending AS (
    SELECT user_id,
           items->0->>'plan_id' AS plan_id,
           items->0->>'plan_item_id' AS item_id,
           recommendation_snapshot->>'plan_id' AS snapshot_plan_id,
           recommendation_snapshot->>'plan_item_id' AS snapshot_item_id,
           items->0->>'product_id' AS product_id
    FROM orders
    WHERE status = 'pending_payment'
      AND CASE WHEN jsonb_typeof(items) = 'array' THEN jsonb_array_length(items) = 1 ELSE false END
      AND (recommendation_snapshot IS NULL OR jsonb_typeof(recommendation_snapshot) IN ('object', 'null'))
)
UPDATE insurance_plan_items AS i
SET status = 'applying', updated_at = CURRENT_TIMESTAMP
FROM insurance_plans AS p, pending AS o
WHERE p.id = i.plan_id AND p.user_id = o.user_id
  AND i.product_id::text = o.product_id
  AND ((p.id::text = o.plan_id AND i.id::text = o.item_id)
    OR (p.id::text = o.snapshot_plan_id AND i.id::text = o.snapshot_item_id))
  AND (o.plan_id IS NULL OR p.id::text = o.plan_id)
  AND (o.item_id IS NULL OR i.id::text = o.item_id)
  AND (o.snapshot_plan_id IS NULL OR p.id::text = o.snapshot_plan_id)
  AND (o.snapshot_item_id IS NULL OR i.id::text = o.snapshot_item_id)
  AND i.status = 'uninsured';

UPDATE insurance_plans AS p
SET status = 'applying', updated_at = CURRENT_TIMESTAMP
WHERE p.status = 'uninsured' AND EXISTS (
    SELECT 1 FROM insurance_plan_items AS i WHERE i.plan_id = p.id AND i.status = 'applying'
);

COMMIT;
