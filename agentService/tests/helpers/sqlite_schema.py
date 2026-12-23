"""统一维护离线单元测试使用的 SQLite 内存库 DDL，消除各测试文件重复建表。"""

from __future__ import annotations

from collections.abc import Iterable
import re
from pathlib import Path

from sqlalchemy import Connection

_BIZ_SEED_SQL = (
    Path(__file__).resolve().parents[3] / "deploy/postgres/init/01-init-biz-schema.sql"
)

_TABLE_DDL: dict[str, tuple[str, ...]] = {
    "users": (
        """
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            username VARCHAR(80) NOT NULL UNIQUE,
            email VARCHAR(160) NOT NULL UNIQUE,
            password_hash VARCHAR(255) NOT NULL DEFAULT '',
            display_name VARCHAR(100),
            role VARCHAR(30) NOT NULL DEFAULT 'user',
            status VARCHAR(30) NOT NULL DEFAULT 'active',
            token_version INTEGER NOT NULL DEFAULT 1,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "products": (
        """
        CREATE TABLE products (
            id BIGINT PRIMARY KEY,
            name VARCHAR(200) NOT NULL,
            clause_name VARCHAR(300) NOT NULL,
            category VARCHAR(50) NOT NULL,
            insurer VARCHAR(120) NOT NULL,
            image_url TEXT,
            description TEXT,
            min_premium NUMERIC(14,2),
            max_premium NUMERIC(14,2),
            target_group VARCHAR(300),
            highlights TEXT,
            status VARCHAR(30) NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "product_underwriting_rules": (
        """
        CREATE TABLE product_underwriting_rules (
            product_id BIGINT PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
            age_min INT,
            age_max INT,
            min_days INT NOT NULL DEFAULT 0,
            min_months INT NOT NULL DEFAULT 0,
            amounts JSON NOT NULL DEFAULT '[]',
            periods JSON NOT NULL DEFAULT '[]',
            payments JSON NOT NULL DEFAULT '[]',
            occupation_options JSON DEFAULT NULL,
            deductible INT,
            match_payment BOOLEAN NOT NULL DEFAULT 0,
            health_required BOOLEAN NOT NULL DEFAULT 1,
            guardian_required BOOLEAN NOT NULL DEFAULT 0,
            amount_label VARCHAR(120),
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "rate_table_files": (
        """
        CREATE TABLE rate_table_files (
            id CHAR(32) PRIMARY KEY,
            product_id BIGINT NOT NULL REFERENCES products(id),
            file_name VARCHAR(300) NOT NULL,
            file_path VARCHAR(500) NOT NULL,
            file_hash VARCHAR(64),
            parser_version VARCHAR(50),
            status VARCHAR(20) NOT NULL,
            validation_report JSON,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            activated_at DATETIME
        )
        """,
    ),
    "rate_plans": (
        """
        CREATE TABLE rate_plans (
            id CHAR(32) PRIMARY KEY,
            product_id BIGINT NOT NULL REFERENCES products(id),
            plan_code VARCHAR(80) NOT NULL,
            plan_name VARCHAR(200) NOT NULL,
            rate_type VARCHAR(50) NOT NULL,
            currency VARCHAR(10) NOT NULL DEFAULT 'CNY',
            required_params JSON NOT NULL DEFAULT '[]',
            optional_params JSON NOT NULL DEFAULT '[]',
            status VARCHAR(20) NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "rate_table_items": (
        """
        CREATE TABLE rate_table_items (
            id CHAR(32) PRIMARY KEY,
            rate_file_id CHAR(32) REFERENCES rate_table_files(id),
            product_id BIGINT NOT NULL REFERENCES products(id),
            plan_code VARCHAR(80) NOT NULL,
            rate_type VARCHAR(50) NOT NULL,
            age_min INT,
            age_max INT,
            gender VARCHAR(20) NOT NULL DEFAULT 'all',
            occupation_class VARCHAR(20) NOT NULL DEFAULT 'all',
            social_security VARCHAR(20) NOT NULL DEFAULT 'all',
            payment_period VARCHAR(50),
            coverage_period VARCHAR(50),
            coverage_amount NUMERIC(14,2),
            deductible NUMERIC(14,2),
            dimensions JSON NOT NULL DEFAULT '{}',
            rate_value NUMERIC(18,6),
            premium NUMERIC(14,2),
            source_page INT,
            source_table VARCHAR(200),
            status VARCHAR(20) NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "product_pricing_schemas": (
        """
        CREATE TABLE product_pricing_schemas (
            id CHAR(32) PRIMARY KEY,
            product_id BIGINT NOT NULL REFERENCES products(id),
            scenario VARCHAR(80) NOT NULL,
            schema_version VARCHAR(80) NOT NULL,
            schema_json JSON NOT NULL,
            schema_hash VARCHAR(64),
            status VARCHAR(20) NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            activated_at DATETIME
        )
        """,
    ),
    "insurer_api_adapters": (
        """
        CREATE TABLE insurer_api_adapters (
            id CHAR(32) PRIMARY KEY,
            insurer_code VARCHAR(80) NOT NULL UNIQUE,
            adapter_type VARCHAR(40) NOT NULL,
            adapter_name VARCHAR(120) NOT NULL,
            base_url VARCHAR(500),
            auth_type VARCHAR(40) NOT NULL DEFAULT 'none',
            config JSON NOT NULL DEFAULT '{}',
            status VARCHAR(20) NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "product_pricing_bindings": (
        """
        CREATE TABLE product_pricing_bindings (
            id CHAR(32) PRIMARY KEY,
            product_id BIGINT NOT NULL REFERENCES products(id),
            pricing_schema_id CHAR(32) NOT NULL REFERENCES product_pricing_schemas(id),
            adapter_id CHAR(32) NOT NULL REFERENCES insurer_api_adapters(id),
            external_product_code VARCHAR(120) NOT NULL,
            api_code VARCHAR(120) NOT NULL,
            field_mapping JSON NOT NULL DEFAULT '{}',
            response_mapping JSON NOT NULL DEFAULT '{}',
            mock_config JSON NOT NULL DEFAULT '{}',
            status VARCHAR(20) NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "premium_quotes": (
        """
        CREATE TABLE premium_quotes (
            id CHAR(32) PRIMARY KEY,
            user_id BIGINT REFERENCES users(id),
            product_id BIGINT NOT NULL REFERENCES products(id),
            request_params JSON NOT NULL,
            result JSON NOT NULL,
            total_premium NUMERIC(14,2) NOT NULL,
            pricing_mode VARCHAR(30) NOT NULL,
            expires_at DATETIME NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            pricing_schema_id CHAR(32) REFERENCES product_pricing_schemas(id),
            schema_version VARCHAR(80),
            adapter_id CHAR(32) REFERENCES insurer_api_adapters(id),
            answers JSON,
            external_request JSON,
            external_response JSON
        )
        """,
    ),
    "insurance_plans": (
        """
        CREATE TABLE insurance_plans (
            id CHAR(32) PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id),
            plan_name VARCHAR(120) NOT NULL,
            summary TEXT,
            insured_profile JSON NOT NULL DEFAULT '{}',
            annual_premium_budget NUMERIC(14,2),
            status VARCHAR(30) NOT NULL DEFAULT 'uninsured',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "insurance_plan_confirmations": (
        """
        CREATE TABLE insurance_plan_confirmations (
            thread_id CHAR(32) NOT NULL,
            draft_id CHAR(32) NOT NULL,
            user_id BIGINT NOT NULL REFERENCES users(id),
            change_fingerprint VARCHAR(64),
            plan_id CHAR(32) UNIQUE REFERENCES insurance_plans(id) ON DELETE SET NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            PRIMARY KEY (thread_id, draft_id)
        )
        """,
    ),
    "insurance_plan_items": (
        """
        CREATE TABLE insurance_plan_items (
            id CHAR(32) PRIMARY KEY,
            plan_id CHAR(32) NOT NULL REFERENCES insurance_plans(id) ON DELETE CASCADE,
            product_id BIGINT NOT NULL REFERENCES products(id),
            priority INTEGER NOT NULL,
            recommendation_reason TEXT,
            annual_premium_budget NUMERIC(14,2),
            status VARCHAR(30) NOT NULL DEFAULT 'uninsured',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "orders": (
        """
        CREATE TABLE orders (
            id CHAR(32) PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id),
            thread_id CHAR(32),
            order_number VARCHAR(40) NOT NULL UNIQUE,
            confirmation_id VARCHAR(60) UNIQUE,
            idempotency_key VARCHAR(160) UNIQUE,
            idempotency_fingerprint VARCHAR(64),
            quote_id CHAR(32) REFERENCES premium_quotes(id),
            plan_id CHAR(32) REFERENCES insurance_plans(id) ON DELETE SET NULL,
            plan_item_id CHAR(32) REFERENCES insurance_plan_items(id) ON DELETE SET NULL,
            items JSON NOT NULL,
            quote_ids JSON NOT NULL,
            total_premium NUMERIC(14,2) NOT NULL,
            recommendation_snapshot JSON,
            status VARCHAR(30) NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
        """
        CREATE UNIQUE INDEX uk_orders_active_quote_v2
        ON orders (user_id, quote_id)
        WHERE status <> 'cancelled' AND quote_id IS NOT NULL
        """,
    ),
    "policies": (
        """
        CREATE TABLE policies (
            id CHAR(32) PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id),
            product_id BIGINT NOT NULL REFERENCES products(id),
            policy_number VARCHAR(60) NOT NULL UNIQUE,
            status VARCHAR(20) NOT NULL,
            effective_at DATETIME NOT NULL,
            expires_at DATETIME,
            application_no VARCHAR(60) UNIQUE,
            holder_name VARCHAR(80),
            insured_name VARCHAR(80),
            insured_id_no_masked VARCHAR(40),
            insured_phone VARCHAR(40),
            coverage_amount NUMERIC(14,2),
            premium_amount NUMERIC(14,2),
            payment_frequency VARCHAR(30),
            beneficiary JSON,
            policy_snapshot JSON,
            coverage_snapshot JSON,
            paid_at DATETIME,
            issued_at DATETIME,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "claims": (
        """
        CREATE TABLE claims (
            client_request_id CHAR(32),
            request_fingerprint VARCHAR(64),
            incident_at DATETIME,
            id CHAR(32) PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id),
            thread_id CHAR(32),
            draft_id CHAR(32),
            policy_id CHAR(32) REFERENCES policies(id),
            product_id BIGINT REFERENCES products(id),
            claim_number VARCHAR(60) UNIQUE,
            claim_type VARCHAR(50) NOT NULL,
            requested_amount NUMERIC(14,2),
            approved_amount NUMERIC(14,2),
            legacy_amount NUMERIC(14,2),
            description TEXT,
            status VARCHAR(30) NOT NULL,
            review_note TEXT,
            submitted_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            reviewed_at DATETIME,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            UNIQUE(user_id, client_request_id)
        )
        """,
        """
        CREATE UNIQUE INDEX uk_claims_thread_draft
        ON claims(thread_id, draft_id)
        WHERE thread_id IS NOT NULL AND draft_id IS NOT NULL
        """,
    ),
    "parent_chunks": (
        """
        CREATE TABLE parent_chunks (
            id CHAR(32) PRIMARY KEY,
            product_id BIGINT NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            clause_name VARCHAR(300) NOT NULL,
            section_path JSON NOT NULL DEFAULT '[]',
            content TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "rag_ingestion_manifest": (
        """
        CREATE TABLE rag_ingestion_manifest (
            product_id BIGINT PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
            content_hash TEXT NOT NULL,
            input_hash TEXT,
            parent_counts JSON NOT NULL DEFAULT '{}',
            previous_manifest JSON,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "human_handoff_tickets": (
        """
        CREATE TABLE human_handoff_tickets (
            id CHAR(32) PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id),
            thread_id CHAR(32) NOT NULL,
            draft_id CHAR(32) NOT NULL,
            category VARCHAR(50) NOT NULL,
            reason TEXT NOT NULL,
            contact_name VARCHAR(100),
            contact_phone VARCHAR(40),
            policy_no VARCHAR(80),
            preferred_time VARCHAR(100),
            status VARCHAR(30) NOT NULL DEFAULT 'open',
            handler_note TEXT,
            handled_at DATETIME,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            UNIQUE(thread_id, draft_id)
        )
        """,
    ),
    "chat_threads": (
        """
        CREATE TABLE chat_threads (
            id CHAR(32) PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id),
            title VARCHAR(200) NOT NULL DEFAULT '新会话',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
    "agent_audit_logs": (
        """
        CREATE TABLE agent_audit_logs (
            id CHAR(32) PRIMARY KEY,
            entity_type VARCHAR(30) NOT NULL,
            entity_id CHAR(32) NOT NULL,
            action VARCHAR(50) NOT NULL,
            operator_type VARCHAR(30) NOT NULL,
            operator_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
            operator_name VARCHAR(120) NOT NULL,
            before_state JSON NOT NULL DEFAULT '{}',
            after_state JSON NOT NULL DEFAULT '{}',
            note TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
        )
        """,
    ),
}

ALL_SQLITE_TABLES = tuple(_TABLE_DDL.keys())


def create_sqlite_tables(
    connection: Connection,
    tables: Iterable[str] | None = None,
) -> None:
    """按外键拓扑顺序在 SQLite 内存测试库中创建指定表集合。"""
    selected = set(tables) if tables is not None else set(ALL_SQLITE_TABLES)
    unknown = selected - set(_TABLE_DDL)
    if unknown:
        raise ValueError(f"未知测试表名: {sorted(unknown)}")

    for table_name in ALL_SQLITE_TABLES:
        if table_name not in selected:
            continue
        for statement in _TABLE_DDL[table_name]:
            connection.exec_driver_sql(statement)


def seed_sqlite_underwriting_rules(
    connection: Connection,
    product_ids: Iterable[int],
) -> None:
    """从初始化脚本提取指定产品的承保规则并写入 SQLite 测试表。"""
    wanted = set(product_ids)
    if not wanted:
        return
    sql = _BIZ_SEED_SQL.read_text(encoding="utf-8")
    match = re.search(
        r"INSERT INTO product_underwriting_rules\s*\(.*?\)\s*VALUES\s*(.*?)(?=\nON CONFLICT)",
        sql,
        re.S,
    )
    if not match:
        raise ValueError("初始化脚本中未找到 product_underwriting_rules 种子数据")
    values_block = match.group(1)
    selected_rows: list[str] = []
    for raw_line in values_block.splitlines():
        line = raw_line.strip().rstrip(",")
        if not line.startswith("("):
            continue
        pid_match = re.match(r"^\((\d+),", line)
        if pid_match and int(pid_match.group(1)) in wanted:
            selected_rows.append(line.replace("::jsonb", ""))
    if not selected_rows:
        return
    insert_sql = (
        "INSERT INTO product_underwriting_rules "
        "(product_id, age_min, age_max, min_days, min_months, amounts, periods, payments, occupation_options, deductible, "
        "match_payment, health_required, guardian_required, amount_label) "
        f"VALUES {', '.join(selected_rows)}"
    )
    connection.exec_driver_sql(insert_sql)
