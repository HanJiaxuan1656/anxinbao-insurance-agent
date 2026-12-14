"""将指定用户的业务数据与 LangGraph 对话历史导出为幂等 PostgreSQL 初始化 SQL。"""

from __future__ import annotations

import argparse
from datetime import datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from uuid import UUID

from dotenv import load_dotenv
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
import psycopg

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PROJECT_ROOT.parent
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

from app.core.config import settings

DEFAULT_OUTPUT_PATH = REPO_ROOT / "deploy" / "postgres" / "init" / "03-seed-demo-data.sql"

_CONCURRENTLY_RE = re.compile(r"\bCREATE\s+INDEX\s+CONCURRENTLY\b", re.IGNORECASE)
_CONTROL_REPLACERS = str.maketrans(
    {
        "\\": "\\\\",
        "'": "''",
        "\n": "\\n",
        "\r": "\\r",
        "\t": "\\t",
    }
)


def sanitize_checkpointer_ddl(migrations: tuple[str, ...] | list[str]) -> list[str]:
    """将 LangGraph checkpointer 迁移语句整理为可在初始化脚本和事务内安全执行的 DDL。"""
    statements: list[str] = []
    for raw in migrations:
        stmt = raw.strip()
        if not stmt or stmt.upper().rstrip(";") == "SELECT 1":
            continue
        stmt = _CONCURRENTLY_RE.sub("CREATE INDEX", stmt)
        if not stmt.endswith(";"):
            stmt += ";"
        statements.append(stmt)
    return statements


def escape_pg_estring(text: str) -> str:
    """将文本转为 PostgreSQL E'...' 扩展转义字符串，兼容不同 standard_conforming_strings 设置。"""
    if "\x00" in text:
        raise ValueError("导出的文本包含 PostgreSQL 不允许的 NUL(\\x00) 字节")
    return f"E'{text.translate(_CONTROL_REPLACERS)}'"


def format_sql_literal(value: Any, udt_name: str) -> str:
    """按 PostgreSQL 列类型（udt_name）安全序列化为 SQL 字面量。"""
    if value is None:
        return "NULL"
    if udt_name == "bool" or isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if udt_name == "bytea" or isinstance(value, (bytes, bytearray, memoryview)):
        hex_data = bytes(value).hex()
        return f"E'\\\\x{hex_data}'::bytea"
    if udt_name == "jsonb":
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        return f"{escape_pg_estring(encoded)}::jsonb"
    if udt_name.startswith("_"):
        elem_type = udt_name[1:]
        items = list(value)
        if not items:
            return f"ARRAY[]::{elem_type}[]"
        formatted_items = ", ".join(format_sql_literal(item, elem_type) for item in items)
        return f"ARRAY[{formatted_items}]::{elem_type}[]"
    if udt_name == "uuid" or isinstance(value, UUID):
        return f"'{value}'::uuid"
    if udt_name == "timestamptz" or isinstance(value, datetime):
        return f"'{value.isoformat()}'::timestamptz"
    if udt_name in ("int2", "int4", "int8", "numeric", "float4", "float8") or isinstance(
        value, (int, float, Decimal)
    ):
        return str(value)
    return escape_pg_estring(str(value))


def _load_table_columns(
    cur: psycopg.Cursor[Any], table_names: list[str]
) -> dict[str, list[tuple[str, str]]]:
    cur.execute(
        """
        SELECT table_name, column_name, udt_name
        FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = ANY(%s)
        ORDER BY table_name, ordinal_position
        """,
        (table_names,),
    )
    columns_by_table: dict[str, list[tuple[str, str]]] = {t: [] for t in table_names}
    for table_name, column_name, udt_name in cur.fetchall():
        columns_by_table[table_name].append((column_name, udt_name))
    return columns_by_table


def _format_inserts(
    table: str,
    columns: list[tuple[str, str]],
    rows: list[tuple[Any, ...]],
) -> list[str]:
    if not rows:
        return []
    col_list = ", ".join(col for col, _ in columns)
    lines = [f"-- {table} ({len(rows)} rows)"]
    for row in rows:
        values = ", ".join(
            format_sql_literal(val, udt_name)
            for val, (_, udt_name) in zip(row, columns, strict=True)
        )
        lines.append(
            f"INSERT INTO {table} ({col_list}) VALUES ({values}) ON CONFLICT DO NOTHING;"
        )
    lines.append("")
    return lines


def export_user_seed_sql(
    *,
    db_url: str,
    username: str,
) -> tuple[str, dict[str, int]]:
    """从 PostgreSQL 读取指定用户完整数据与对话快照，生成幂等 SQL 字符串。"""
    ordered_tables = [
        "checkpoint_migrations",
        "users",
        "insurance_plans",
        "insurance_plan_items",
        "insurance_plan_confirmations",
        "premium_quotes",
        "orders",
        "policies",
        "claims",
        "human_handoff_tickets",
        "chat_threads",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
    ]
    counts: dict[str, int] = {}

    with psycopg.connect(db_url, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            columns_by_table = _load_table_columns(cur, ordered_tables)
            missing_tables = [t for t, cols in columns_by_table.items() if not cols]
            if missing_tables:
                raise RuntimeError(f"数据库中缺少必要表：{', '.join(missing_tables)}")

            cur.execute("SELECT id FROM users WHERE username = %s", (username,))
            user_row = cur.fetchone()
            if user_row is None:
                raise RuntimeError(f"未找到用户名为 {username!r} 的账号")
            user_id: int = user_row[0]

            def fetch_rows(table: str, where_sql: str = "", params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
                cols = ", ".join(col for col, _ in columns_by_table[table])
                sql = f"SELECT {cols} FROM {table}"
                if where_sql:
                    sql += f" WHERE {where_sql}"
                cur.execute(sql, params)
                rows = cur.fetchall()
                counts[table] = len(rows)
                return rows

            migrations_rows = fetch_rows("checkpoint_migrations")
            users_rows = fetch_rows("users", "id = %s", (user_id,))
            plans_rows = fetch_rows("insurance_plans", "user_id = %s", (user_id,))
            plan_ids = [row[0] for row in plans_rows]
            plan_items_rows = (
                fetch_rows("insurance_plan_items", "plan_id = ANY(%s)", (plan_ids,))
                if plan_ids
                else []
            )
            counts.setdefault("insurance_plan_items", 0)
            confirmations_rows = fetch_rows("insurance_plan_confirmations", "user_id = %s", (user_id,))
            quotes_rows = fetch_rows("premium_quotes", "user_id = %s", (user_id,))
            orders_rows = fetch_rows("orders", "user_id = %s", (user_id,))
            policies_rows = fetch_rows("policies", "user_id = %s", (user_id,))
            claims_rows = fetch_rows("claims", "user_id = %s", (user_id,))
            tickets_rows = fetch_rows("human_handoff_tickets", "user_id = %s", (user_id,))
            threads_rows = fetch_rows("chat_threads", "user_id = %s", (user_id,))

            thread_ids = [str(row[0]) for row in threads_rows]
            if thread_ids:
                checkpoints_rows = fetch_rows(
                    "checkpoints", "thread_id = ANY(%s)", (thread_ids,)
                )
                blobs_rows = fetch_rows(
                    "checkpoint_blobs", "thread_id = ANY(%s)", (thread_ids,)
                )
                writes_rows = fetch_rows(
                    "checkpoint_writes", "thread_id = ANY(%s)", (thread_ids,)
                )
            else:
                checkpoints_rows, blobs_rows, writes_rows = [], [], []
                counts["checkpoints"] = 0
                counts["checkpoint_blobs"] = 0
                counts["checkpoint_writes"] = 0

    lines: list[str] = [
        f"-- Auto-generated demo seed data for user '{username}' (id={user_id}).",
        "-- Generated by agentService/scripts/export_demo_seed.py",
        "-- Safe for fresh docker-entrypoint-initdb.d startup and idempotent replay.",
        "",
        "BEGIN;",
        "",
        "-- ==== LangGraph Checkpointer DDL ====",
        *sanitize_checkpointer_ddl(AsyncPostgresSaver.MIGRATIONS),
        "",
    ]

    table_data = [
        ("checkpoint_migrations", migrations_rows),
        ("users", users_rows),
        ("insurance_plans", plans_rows),
        ("insurance_plan_items", plan_items_rows),
        ("insurance_plan_confirmations", confirmations_rows),
        ("premium_quotes", quotes_rows),
        ("orders", orders_rows),
        ("policies", policies_rows),
        ("claims", claims_rows),
        ("human_handoff_tickets", tickets_rows),
        ("chat_threads", threads_rows),
        ("checkpoints", checkpoints_rows),
        ("checkpoint_blobs", blobs_rows),
        ("checkpoint_writes", writes_rows),
    ]
    for table, rows in table_data:
        lines.extend(_format_inserts(table, columns_by_table[table], rows))

    lines.extend(
        [
            "-- 保证后续新用户注册时自增主键不与演示账号冲突",
            "SELECT setval(",
            "    pg_get_serial_sequence('users', 'id'),",
            "    GREATEST((SELECT COALESCE(MAX(id), 1) FROM users), 1),",
            "    true",
            ");",
            "",
            "COMMIT;",
            "",
        ]
    )
    return "\n".join(lines), counts


def write_sql_atomically(output_path: Path, sql_text: str) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(f"{output_path.suffix}.tmp.{os.getpid()}")
    try:
        tmp_path.write_text(sql_text, encoding="utf-8", newline="\n")
        tmp_path.replace(output_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="导出指定演示账号的业务记录与 LangGraph 对话历史为初始化 SQL"
    )
    parser.add_argument(
        "--username",
        default="test",
        help="需要导出的演示用户名（默认：test）",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help=f"输出 SQL 文件路径（默认：{DEFAULT_OUTPUT_PATH}）",
    )
    parser.add_argument(
        "--db-url",
        default=None,
        help="可选 PostgreSQL 连接串；默认使用 settings.db.checkpoint_url",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    db_url = args.db_url or settings.db.checkpoint_url
    sql_text, counts = export_user_seed_sql(db_url=db_url, username=args.username)
    write_sql_atomically(args.output, sql_text)
    summary = ", ".join(f"{table}={count}" for table, count in counts.items())
    print(f"已导出演示账号 {args.username!r} 到 {args.output} ({summary})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
