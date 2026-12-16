-- 修改和删除使用同一确认键，指纹绑定操作、目标快照及新内容。
ALTER TABLE insurance_plan_confirmations
    ADD COLUMN IF NOT EXISTS change_fingerprint VARCHAR(64);
