-- ==== V15__human_handoff_tickets.sql ====
-- 与 deploy/postgres/init/01-init-biz-schema.sql 的 V15 编号段同源。
-- 全部语句幂等，可重复执行；用于已初始化的库补齐人工服务工单表与客服处理字段。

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
    handler_note TEXT,
    handled_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_human_handoff_tickets_thread_draft
        UNIQUE (thread_id, draft_id),
    CONSTRAINT chk_human_handoff_tickets_status
        CHECK (status IN ('open', 'in_progress', 'unreachable', 'escalated', 'resolved', 'closed'))
);

-- 已初始化过的库重跑本脚本时，幂等补齐客服处理字段并放宽状态约束。
-- 新枚举是旧枚举的超集，重建约束不会与存量数据冲突。
ALTER TABLE human_handoff_tickets ADD COLUMN IF NOT EXISTS handler_note TEXT;
ALTER TABLE human_handoff_tickets ADD COLUMN IF NOT EXISTS handled_at TIMESTAMP WITH TIME ZONE;
ALTER TABLE human_handoff_tickets DROP CONSTRAINT IF EXISTS chk_human_handoff_tickets_status;
ALTER TABLE human_handoff_tickets ADD CONSTRAINT chk_human_handoff_tickets_status
    CHECK (status IN ('open', 'in_progress', 'unreachable', 'escalated', 'resolved', 'closed'));

CREATE INDEX IF NOT EXISTS idx_human_handoff_tickets_user_created
    ON human_handoff_tickets(user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_human_handoff_tickets_thread
    ON human_handoff_tickets(thread_id);

CREATE INDEX IF NOT EXISTS idx_human_handoff_tickets_status_created
    ON human_handoff_tickets(status, created_at DESC);

COMMENT ON TABLE human_handoff_tickets IS '用户确认后创建的人工服务工单';
COMMENT ON COLUMN human_handoff_tickets.user_id IS '工单所属用户';
COMMENT ON COLUMN human_handoff_tickets.thread_id IS '来源客服会话';
COMMENT ON COLUMN human_handoff_tickets.draft_id IS '用户确认的服务工单草稿';
COMMENT ON COLUMN human_handoff_tickets.contact_phone IS '用户侧接口返回时脱敏，客服侧接口返回完整值';
COMMENT ON COLUMN human_handoff_tickets.policy_no IS '用户侧接口返回时脱敏，客服侧接口返回完整值';
COMMENT ON COLUMN human_handoff_tickets.handler_note IS '客服处理备注或向上反馈内容';
COMMENT ON COLUMN human_handoff_tickets.handled_at IS '客服最近一次更新处理结果的时间';
