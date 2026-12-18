"""V26: structured occupation/period rules, user roles, and agent audit logs.

Revision ID: 0002_v26_rules_rbac_audit
Revises: 0001_v25_baseline
Create Date: 2026-12-17
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0002_v26_rules_rbac_audit"
down_revision: Union[str, None] = "0001_v25_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE
            prod_count INT := 0;
            v25_rule_count INT := 0;
        BEGIN
            IF to_regclass('products') IS NOT NULL THEN
                SELECT count(*) INTO prod_count FROM products;
            END IF;

            IF prod_count > 0 THEN
                IF to_regclass('product_underwriting_rules') IS NULL THEN
                    RAISE EXCEPTION '存量库升级阻断：缺少 product_underwriting_rules 表，请先执行 deploy/postgres/migrations/V25__architecture_normalization.sql 再执行 alembic stamp 0001_v25_baseline 与 upgrade head';
                END IF;
                IF NOT EXISTS (
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'orders'
                      AND column_name = 'quote_id'
                ) THEN
                    RAISE EXCEPTION '存量库升级阻断：orders 表缺少 V25 外键列 quote_id，请先执行 V25__architecture_normalization.sql 完成存量回填';
                END IF;
                SELECT count(*) INTO v25_rule_count
                FROM product_underwriting_rules
                WHERE product_id BETWEEN 1 AND 48
                  AND age_min IS NOT NULL
                  AND age_max IS NOT NULL;
                IF v25_rule_count <> 48 THEN
                    RAISE EXCEPTION '存量库升级阻断：product_underwriting_rules 仅检测到 % 条基线规则，请先执行 V25__architecture_normalization.sql', v25_rule_count;
                END IF;
            END IF;
        END $$;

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

        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS role VARCHAR(30) NOT NULL DEFAULT 'user';

        ALTER TABLE users DROP CONSTRAINT IF EXISTS chk_users_role;
        ALTER TABLE users ADD CONSTRAINT chk_users_role CHECK (role IN ('user', 'agent', 'admin'));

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

        DO $$
        DECLARE
            prod_count INT := 0;
            complete_rules INT := 0;
        BEGIN
            IF to_regclass('products') IS NOT NULL THEN
                SELECT count(*) INTO prod_count FROM products;
            END IF;
            IF prod_count > 0 THEN
                SELECT count(*) INTO complete_rules
                FROM product_underwriting_rules
                WHERE product_id BETWEEN 1 AND 48
                  AND occupation_options IS NOT NULL
                  AND jsonb_typeof(occupation_options) = 'array'
                  AND jsonb_typeof(periods) = 'array'
                  AND jsonb_array_length(periods) > 0;
                IF complete_rules <> 48 THEN
                    RAISE EXCEPTION 'V26 完整性校验失败：1..48 号产品完整规则数应为 48，实际=%', complete_rules;
                END IF;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS agent_audit_logs;
        ALTER TABLE users DROP CONSTRAINT IF EXISTS chk_users_role;
        ALTER TABLE users DROP COLUMN IF EXISTS role;
        ALTER TABLE product_underwriting_rules DROP COLUMN IF EXISTS occupation_options;
        """
    )
