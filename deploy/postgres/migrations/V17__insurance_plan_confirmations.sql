-- ==== V17__insurance_plan_confirmations.sql ====
-- 回执与方案同时提交。删除未投保方案时保留确认记录，旧检查点不能再创建方案。
CREATE TABLE IF NOT EXISTS insurance_plan_confirmations (
    thread_id UUID NOT NULL,
    draft_id UUID NOT NULL,
    user_id BIGINT NOT NULL REFERENCES users(id),
    plan_id UUID UNIQUE REFERENCES insurance_plans(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (thread_id, draft_id)
);

COMMENT ON TABLE insurance_plan_confirmations IS '按会话和草稿唯一的方案保存回执';
COMMENT ON COLUMN insurance_plan_confirmations.plan_id IS '首次保存的方案，方案删除后置空，草稿仍已使用';
