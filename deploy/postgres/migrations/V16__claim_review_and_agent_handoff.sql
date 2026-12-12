-- ==== V16__claim_review_and_agent_handoff.sql ====
-- 与 deploy/postgres/init/01-init-biz-schema.sql 的 V16 编号段同源。
-- 全部语句幂等，可重复执行；用于已初始化的库补齐理赔审核与对话报案幂等字段。

ALTER TABLE claims
    ADD COLUMN IF NOT EXISTS thread_id UUID,
    ADD COLUMN IF NOT EXISTS draft_id UUID,
    ADD COLUMN IF NOT EXISTS review_note TEXT,
    ADD COLUMN IF NOT EXISTS reviewed_at TIMESTAMP WITH TIME ZONE;

CREATE UNIQUE INDEX IF NOT EXISTS uk_claims_thread_draft
    ON claims(thread_id, draft_id)
    WHERE thread_id IS NOT NULL AND draft_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_claims_status_submitted
    ON claims(status, submitted_at DESC);

COMMENT ON COLUMN claims.thread_id IS '对话报案来源会话主键，个人中心直接提交时为空';
COMMENT ON COLUMN claims.draft_id IS '对话报案草稿标识，与 thread_id 组合保证幂等创建';
COMMENT ON COLUMN claims.review_note IS '理赔审核备注或驳回原因';
COMMENT ON COLUMN claims.reviewed_at IS '最近一次审核处理时间';
