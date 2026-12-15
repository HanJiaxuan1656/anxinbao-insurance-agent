-- 仅用于已跑过早期 V20 的库。必须在同一连接提供升级前备份中的临时表，见迁移说明。
-- 按旧快照判断金额来源，不根据现在的审核状态推断；保留升级后新核定的金额。
BEGIN;
UPDATE claims AS c
SET legacy_amount = old.amount, requested_amount = NULL
FROM pg_temp.claims_before_v20 AS old
WHERE c.id = old.id AND c.user_id = old.user_id
  AND (old.status IN ('reviewing', 'rejected')
       OR (old.status = 'submitted' AND old.reviewed_at IS NOT NULL))
  AND old.amount IS NOT NULL AND c.requested_amount = old.amount
  AND c.legacy_amount IS NULL;
COMMIT;
