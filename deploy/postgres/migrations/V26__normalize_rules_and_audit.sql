-- V26: 承保职业/期限规则全面结构化入库、用户角色字段与工作台审计日志表

-- 1) product_underwriting_rules 补充结构化 occupation_options 列，并填齐 1..48 号产品的职业与期限规则
ALTER TABLE product_underwriting_rules
    ADD COLUMN IF NOT EXISTS occupation_options JSONB DEFAULT NULL;

UPDATE product_underwriting_rules AS r
SET occupation_options = v.occupation_options,
    periods = v.periods,
    updated_at = CURRENT_TIMESTAMP
FROM (
    VALUES
    (1,  '[]'::jsonb,                   '["to_70", "lifetime"]'::jsonb),
    (2,  '["1", "2", "3", "4"]'::jsonb, '["to_70", "lifetime"]'::jsonb),
    (3,  '["1", "2", "3", "4"]'::jsonb, '["to_70", "lifetime"]'::jsonb),
    (4,  '["1", "2", "3", "4"]'::jsonb, '["1y"]'::jsonb),
    (5,  '["1", "2", "3", "4"]'::jsonb, '["1y"]'::jsonb),
    (6,  '[]'::jsonb,                   '["1y"]'::jsonb),
    (7,  '[]'::jsonb,                   '["lifetime"]'::jsonb),
    (8,  '[]'::jsonb,                   '["lifetime"]'::jsonb),
    (9,  '[]'::jsonb,                   '["lifetime"]'::jsonb),
    (10, '["1", "2", "3"]'::jsonb,      '["1y"]'::jsonb),
    (11, '["1", "2", "3"]'::jsonb,      '["1y"]'::jsonb),
    (12, '["1-4", "5-6"]'::jsonb,       '["1y"]'::jsonb),
    (13, '["1", "2", "3", "4"]'::jsonb, '["lifetime"]'::jsonb),
    (14, '["1", "2"]'::jsonb,           '["to_30"]'::jsonb),
    (15, '["1", "2", "3", "4"]'::jsonb, '["lifetime"]'::jsonb),
    (16, '[]'::jsonb,                   '["1y"]'::jsonb),
    (17, '["1", "2", "3", "4"]'::jsonb, '["1y"]'::jsonb),
    (18, '[]'::jsonb,                   '["1y"]'::jsonb),
    (19, '[]'::jsonb,                   '["lifetime"]'::jsonb),
    (20, '["1", "2", "3", "4"]'::jsonb, '["20y", "30y", "to_60", "to_70"]'::jsonb),
    (21, '[]'::jsonb,                   '["lifetime"]'::jsonb),
    (22, '["1", "2", "3"]'::jsonb,      '["1y"]'::jsonb),
    (23, '["1-4", "5-6"]'::jsonb,       '["1y"]'::jsonb),
    (24, '["1-4", "5-6"]'::jsonb,       '["1y"]'::jsonb),
    (25, '[]'::jsonb,                   '["1y"]'::jsonb),
    (26, '["1", "2", "3", "4"]'::jsonb, '["1y"]'::jsonb),
    (27, '[]'::jsonb,                   '["1y"]'::jsonb),
    (28, '["1", "2", "3", "4"]'::jsonb, '["1y"]'::jsonb),
    (29, '[]'::jsonb,                   '["1y"]'::jsonb),
    (30, '[]'::jsonb,                   '["1y"]'::jsonb),
    (31, '["1", "2", "3", "4"]'::jsonb, '["1y"]'::jsonb),
    (32, '["1", "2"]'::jsonb,           '["1y"]'::jsonb),
    (33, '[]'::jsonb,                   '["1y"]'::jsonb),
    (34, '["1", "2", "3"]'::jsonb,      '["1y"]'::jsonb),
    (35, '["1-4", "5-6"]'::jsonb,       '["1y"]'::jsonb),
    (36, '["1-4", "5-6"]'::jsonb,       '["1y"]'::jsonb),
    (37, '["1", "2"]'::jsonb,           '["1y"]'::jsonb),
    (38, '["1", "2", "3", "4"]'::jsonb, '["1y"]'::jsonb),
    (39, '["1-4", "5-6"]'::jsonb,       '["1y"]'::jsonb),
    (40, '["1-4", "5-6"]'::jsonb,       '["1y"]'::jsonb),
    (41, '["1", "2", "3", "4"]'::jsonb, '["to_70", "lifetime"]'::jsonb),
    (42, '["1", "2"]'::jsonb,           '["lifetime"]'::jsonb),
    (43, '["1", "2", "3", "4"]'::jsonb, '["to_70", "lifetime"]'::jsonb),
    (44, '["1", "2", "3", "4"]'::jsonb, '["to_70", "lifetime"]'::jsonb),
    (45, '[]'::jsonb,                   '["to_70", "lifetime"]'::jsonb),
    (46, '[]'::jsonb,                   '["lifetime"]'::jsonb),
    (47, '["1", "2", "3", "4"]'::jsonb, '["20y", "30y"]'::jsonb),
    (48, '[]'::jsonb,                   '["lifetime"]'::jsonb)
) AS v(product_id, occupation_options, periods)
WHERE r.product_id = v.product_id;

COMMENT ON COLUMN product_underwriting_rules.occupation_options IS '结构化承保职业选项列表；NULL 表示沿用险种默认逻辑，[] 表示无职业限制';

-- 2) users 增加 RBAC 角色字段
ALTER TABLE users
    ADD COLUMN IF NOT EXISTS role VARCHAR(30) NOT NULL DEFAULT 'user';

ALTER TABLE users DROP CONSTRAINT IF EXISTS chk_users_role;
ALTER TABLE users ADD CONSTRAINT chk_users_role CHECK (role IN ('user', 'agent', 'admin'));

COMMENT ON COLUMN users.role IS '账户角色：user / agent / admin';

-- 3) 创建客服与理赔工作台操作审计日志表
CREATE TABLE IF NOT EXISTS agent_audit_logs (
    id UUID PRIMARY KEY,
    entity_type VARCHAR(30) NOT NULL,
    entity_id UUID NOT NULL,
    action VARCHAR(50) NOT NULL,
    operator_type VARCHAR(30) NOT NULL,
    operator_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
    operator_name VARCHAR(120) NOT NULL,
    before_state JSONB NOT NULL DEFAULT '{}'::jsonb,
    after_state JSONB NOT NULL DEFAULT '{}'::jsonb,
    note TEXT,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT chk_agent_audit_entity_type CHECK (entity_type IN ('human_ticket', 'claim')),
    CONSTRAINT chk_agent_audit_operator_type CHECK (operator_type IN ('agent_key', 'user_role'))
);

CREATE INDEX IF NOT EXISTS idx_agent_audit_logs_entity
    ON agent_audit_logs(entity_type, entity_id, created_at DESC);

COMMENT ON TABLE agent_audit_logs IS '客服工单与理赔审核工作台操作审计流水';

-- 4) 迁移后完整性校验
DO $$
DECLARE
    complete_rules INT;
BEGIN
    SELECT count(*)
    INTO complete_rules
    FROM product_underwriting_rules
    WHERE product_id BETWEEN 1 AND 48
      AND occupation_options IS NOT NULL
      AND jsonb_typeof(occupation_options) = 'array'
      AND jsonb_typeof(periods) = 'array'
      AND jsonb_array_length(periods) > 0;

    IF complete_rules <> 48 THEN
        RAISE EXCEPTION 'V26 校验失败：1..48 号产品必须全部具备结构化 occupation_options 与非空 periods，实际=%', complete_rules;
    END IF;

    IF to_regclass('agent_audit_logs') IS NULL THEN
        RAISE EXCEPTION 'V26 校验失败：缺失审计表 agent_audit_logs';
    END IF;
END $$;
