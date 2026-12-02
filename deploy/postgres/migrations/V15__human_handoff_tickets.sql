-- Existing installations: apply to the business database, with ON_ERROR_STOP.
-- Re-runnable; the matching definition is included in init/01-init-biz-schema.sql.
BEGIN;

CREATE TABLE IF NOT EXISTS human_handoff_tickets (
    id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    thread_id UUID NOT NULL,
    draft_id UUID NOT NULL,
    category VARCHAR(50) NOT NULL,
    reason TEXT NOT NULL,
    contact_name VARCHAR(100),
    contact_phone VARCHAR(40),
    policy_no VARCHAR(80),
    preferred_time VARCHAR(100),
    status VARCHAR(30) NOT NULL DEFAULT 'open',
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_human_handoff_tickets_thread_draft UNIQUE (thread_id, draft_id),
    CONSTRAINT chk_human_handoff_tickets_status
        CHECK (status IN ('open', 'in_progress', 'resolved', 'closed'))
);

CREATE INDEX IF NOT EXISTS idx_human_handoff_tickets_user_created
    ON human_handoff_tickets(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_human_handoff_tickets_thread
    ON human_handoff_tickets(thread_id);

COMMENT ON TABLE human_handoff_tickets IS '用户确认后创建的人工服务工单';
COMMENT ON COLUMN human_handoff_tickets.user_id IS '工单所属用户';
COMMENT ON COLUMN human_handoff_tickets.thread_id IS '来源客服会话';
COMMENT ON COLUMN human_handoff_tickets.draft_id IS '用户确认的服务工单草稿';
COMMENT ON COLUMN human_handoff_tickets.contact_phone IS '服务联系手机号，接口返回时脱敏';
COMMENT ON COLUMN human_handoff_tickets.policy_no IS '关联保单号，接口返回时脱敏';

COMMIT;
