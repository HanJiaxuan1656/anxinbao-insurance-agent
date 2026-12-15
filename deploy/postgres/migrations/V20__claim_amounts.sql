-- V19 的审核员可在任意一次处理时覆盖唯一金额。只在原字段尚在时分类一次。
BEGIN;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'claims'::regclass AND attname = 'amount' AND NOT attisdropped
    ) THEN
        ALTER TABLE claims RENAME COLUMN amount TO legacy_amount;
        ALTER TABLE claims ADD COLUMN requested_amount NUMERIC(14,2),
                           ADD COLUMN approved_amount NUMERIC(14,2);
        -- 只有从未处理的提交可认作原申请金额。重审、驳回等状态保留旧值供核对。
        UPDATE claims SET requested_amount = legacy_amount, legacy_amount = NULL
        WHERE status = 'submitted' AND reviewed_at IS NULL AND legacy_amount IS NOT NULL;
        UPDATE claims SET approved_amount = legacy_amount, legacy_amount = NULL
        WHERE status IN ('approved', 'paid') AND legacy_amount IS NOT NULL;
    ELSIF NOT EXISTS (
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'claims'::regclass AND attname = 'legacy_amount' AND NOT attisdropped
    ) THEN
        -- 早期 V20 无法区分已迁移案件和新版原生案件，不按状态批量清空。
        ALTER TABLE claims ADD COLUMN legacy_amount NUMERIC(14,2);
        RAISE WARNING '旧版 V20 已执行。请按迁移说明使用升级前备份核对金额，当前数据未被改写。';
    END IF;
END $$;
COMMENT ON COLUMN claims.requested_amount IS '原始申请金额，未提供或历史值不可还原时为空';
COMMENT ON COLUMN claims.approved_amount IS '审核核定金额，赔付沿用该值，退回重审时清空';
COMMENT ON COLUMN claims.legacy_amount IS '来源待核对的旧版金额，仅作历史留存，不作为原申请额或核定额';
COMMIT;
