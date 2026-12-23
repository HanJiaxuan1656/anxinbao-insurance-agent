"""校验 SQLAlchemy ORM 元数据与 SQLite / PostgreSQL 表结构是否发生漂移。

比对范围：表名、列名、列类型（按方言归一化）、非空约束、外键约束（源列 -> 目标表.目标列）、全表唯一约束/唯一索引（列集合）。

用法：
    python scripts/check_schema_drift.py --sqlite
    python scripts/check_schema_drift.py --pg-url postgresql+psycopg://insurance:ci_password@127.0.0.1:5432/insurance
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
APP_ROOT = SCRIPT_DIR.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import sqlalchemy as sa  # noqa: E402

from app.common.models import Base  # noqa: E402
import app.modules.audit.models  # noqa: F401,E402
import app.modules.auth.models  # noqa: F401,E402
import app.modules.chat_thread.models  # noqa: F401,E402
import app.modules.claim.models  # noqa: F401,E402
import app.modules.human_ticket.models  # noqa: F401,E402
import app.modules.insurance_plan.models  # noqa: F401,E402
import app.modules.order.models  # noqa: F401,E402
import app.modules.policy.models  # noqa: F401,E402
import app.modules.pricing.models  # noqa: F401,E402
import app.modules.product.models  # noqa: F401,E402
import app.rag.models  # noqa: F401,E402

# 明确不属于 ORM 模型管理的表（基础设施/框架表）
ALLOWED_NON_ORM_TABLES = frozenset(
    {
        "alembic_version",
        "app_metadata",
        "checkpoint_blobs",
        "checkpoint_migrations",
        "checkpoint_writes",
        "checkpoints",
        "rag_ingestion_manifest",
    }
)


import re

def _normalize_sql_type(type_obj: sa.types.TypeEngine, dialect: sa.Dialect) -> str:
    """按目标方言编译并归一化列类型，保留 VARCHAR 长度与 NUMERIC 精度。"""
    if isinstance(type_obj, sa.ARRAY):
        return "ARRAY"
    compiled = type_obj.compile(dialect=dialect).upper()
    compiled = re.sub(r"\s+", "", compiled)
    compiled = compiled.replace("CHARACTERVARYING", "VARCHAR")
    compiled = compiled.replace("TIMESTAMPWITHTIMEZONE", "TIMESTAMP")
    compiled = compiled.replace("TIMESTAMPWITHOUTTIMEZONE", "TIMESTAMP")
    compiled = compiled.replace("DATETIME", "TIMESTAMP")
    compiled = compiled.replace("DOUBLEPRECISION", "FLOAT")
    compiled = compiled.replace("DECIMAL", "NUMERIC")
    compiled = compiled.replace("INTEGER", "INT")
    compiled = compiled.replace("BIGINT", "BIGINT")
    if compiled.startswith("ARRAY") or compiled.endswith("[]"):
        return "ARRAY"
    if dialect.name == "sqlite":
        if compiled in ("JSON", "JSONB"):
            return "JSON"
        if compiled == "UUID":
            return "CHAR(32)"
    if compiled == "JSONB":
        return "JSONB"
    return compiled


def _types_compatible(orm_col_type: sa.types.TypeEngine, db_col_type: sa.types.TypeEngine, dialect: sa.Dialect) -> bool:
    orm_norm = _normalize_sql_type(orm_col_type, dialect)
    db_norm = _normalize_sql_type(db_col_type, dialect)
    if orm_norm == db_norm:
        return True
    # SQLite 无原生 ARRAY 类型，测试 DDL 用 TEXT / JSON 存放字符串数组。
    if dialect.name == "sqlite" and orm_norm == "ARRAY" and db_norm in ("TEXT", "JSON"):
        return True
    # SQLite 无原生 UUID 类型，若 ORM 声明 UUID 而 DDL 使用 CHAR(32) 视为等价。
    if dialect.name == "sqlite" and orm_norm == "CHAR(32)" and db_norm in ("CHAR(32)", "UUID"):
        return True
    # PostgreSQL 中 ORM 使用 String/VARCHAR 且 SQL 声明 TEXT 或反过来时严格报错，避免掩盖截断风险。
    return False


def _orm_foreign_keys(table: sa.Table) -> set[tuple[tuple[str, ...], str, tuple[str, ...]]]:
    fks: set[tuple[tuple[str, ...], str, tuple[str, ...]]] = set()
    for fk in table.foreign_key_constraints:
        local_cols = tuple(el.parent.name for el in fk.elements)
        ref_tables = {el.column.table.name for el in fk.elements}
        if len(ref_tables) != 1:
            continue
        ref_table = next(iter(ref_tables))
        ref_cols = tuple(el.column.name for el in fk.elements)
        fks.add((local_cols, ref_table, ref_cols))
    return fks


def _db_foreign_keys(
    inspector: sa.Inspector,
    table_name: str,
) -> set[tuple[tuple[str, ...], str, tuple[str, ...]]]:
    fks: set[tuple[tuple[str, ...], str, tuple[str, ...]]] = set()
    for fk in inspector.get_foreign_keys(table_name):
        local_cols = tuple(fk.get("constrained_columns") or ())
        ref_table = str(fk.get("referred_table") or "")
        ref_cols = tuple(fk.get("referred_columns") or ())
        if local_cols and ref_table and ref_cols:
            fks.add((local_cols, ref_table, ref_cols))
    return fks


def _is_partial_index(index_info: dict) -> bool:
    opts = index_info.get("dialect_options") or {}
    return (
        opts.get("postgresql_where") is not None
        or opts.get("sqlite_where") is not None
    )


def _orm_uniques(table: sa.Table) -> set[tuple[str, ...]]:
    uniques: set[tuple[str, ...]] = set()
    for constraint in table.constraints:
        if isinstance(constraint, sa.UniqueConstraint):
            cols = tuple(sorted(col.name for col in constraint.columns))
            if cols:
                uniques.add(cols)
    for col in table.columns:
        if col.unique:
            uniques.add((col.name,))
    for index in table.indexes:
        if index.unique:
            # 跳过部分唯一索引（带 WHERE 条件），避免与全表唯一约束混淆。
            if index.dialect_options.get("postgresql", {}).get("where") is not None:
                continue
            if index.dialect_options.get("sqlite", {}).get("where") is not None:
                continue
            cols = tuple(sorted(col.name for col in index.columns))
            if cols:
                uniques.add(cols)
    return uniques


def _db_uniques(
    conn: sa.Connection,
    inspector: sa.Inspector,
    table_name: str,
) -> set[tuple[str, ...]]:
    uniques: set[tuple[str, ...]] = set()
    for constraint in inspector.get_unique_constraints(table_name):
        cols = tuple(sorted(c for c in (constraint.get("column_names") or ()) if c))
        if cols:
            uniques.add(cols)
    for index in inspector.get_indexes(table_name):
        if not index.get("unique") or _is_partial_index(index):
            continue
        cols = tuple(sorted(c for c in (index.get("column_names") or ()) if c))
        if cols:
            uniques.add(cols)
    # SQLAlchemy 对 SQLite 行内 UNIQUE（sqlite_autoindex_*）可能不返回约束名，补充读取 PRAGMA index_list。
    if conn.dialect.name == "sqlite":
        for row in conn.exec_driver_sql(f'PRAGMA index_list("{table_name}")').fetchall():
            idx_name, is_unique, origin, is_partial = row[1], row[2], row[3], row[4]
            if not is_unique or is_partial or origin == "pk":
                continue
            info_rows = conn.exec_driver_sql(f'PRAGMA index_info("{idx_name}")').fetchall()
            cols = tuple(sorted(str(info[2]) for info in info_rows if info[2]))
            if cols:
                uniques.add(cols)
    return uniques


def compare_metadata_with_connection(conn: sa.Connection, *, label: str) -> list[str]:
    """比较 Base.metadata 与目标数据库的表名、列名、非空约束、外键及全表唯一性差异。"""
    inspector = sa.inspect(conn)
    db_tables = set(inspector.get_table_names())
    orm_tables = set(Base.metadata.tables)
    diffs: list[str] = []

    missing_tables = sorted(orm_tables - db_tables)
    if missing_tables:
        diffs.append(f"[{label}] 数据库缺少 ORM 表: {missing_tables}")

    unexpected_tables = sorted(db_tables - orm_tables - ALLOWED_NON_ORM_TABLES)
    if unexpected_tables:
        diffs.append(f"[{label}] 数据库存在未登记的非 ORM 表: {unexpected_tables}")

    for table_name in sorted(orm_tables & db_tables):
        table = Base.metadata.tables[table_name]
        orm_cols = {col.name: col for col in table.columns}
        db_cols = {col["name"]: col for col in inspector.get_columns(table_name)}

        missing_cols = sorted(set(orm_cols) - set(db_cols))
        extra_cols = sorted(set(db_cols) - set(orm_cols))
        if missing_cols:
            diffs.append(f"[{label}] 表 {table_name} 缺少 ORM 列: {missing_cols}")
        if extra_cols:
            diffs.append(f"[{label}] 表 {table_name} 存在多余列: {extra_cols}")

        for col_name in sorted(set(orm_cols) & set(db_cols)):
            orm_col = orm_cols[col_name]
            if orm_col.primary_key:
                continue
            orm_nullable = bool(orm_col.nullable)
            db_nullable = bool(db_cols[col_name]["nullable"])
            if orm_nullable != db_nullable:
                diffs.append(
                    f"[{label}] 列 {table_name}.{col_name} 非空约束不一致: "
                    f"ORM nullable={orm_nullable}, DB nullable={db_nullable}"
                )
            if not _types_compatible(orm_col.type, db_cols[col_name]["type"], conn.dialect):
                orm_t = _normalize_sql_type(orm_col.type, conn.dialect)
                db_t = _normalize_sql_type(db_cols[col_name]["type"], conn.dialect)
                diffs.append(
                    f"[{label}] 列 {table_name}.{col_name} 类型不一致: "
                    f"ORM={orm_t}, DB={db_t}"
                )

        orm_fks = _orm_foreign_keys(table)
        db_fks = _db_foreign_keys(inspector, table_name)
        missing_fks = sorted(orm_fks - db_fks)
        if missing_fks:
            diffs.append(f"[{label}] 表 {table_name} 缺少 ORM 外键: {missing_fks}")

        orm_unq = _orm_uniques(table)
        db_unq = _db_uniques(conn, inspector, table_name)
        missing_unq = sorted(orm_unq - db_unq)
        if missing_unq:
            diffs.append(f"[{label}] 表 {table_name} 缺少 ORM 唯一约束/索引: {missing_unq}")

    return diffs


def check_sqlite() -> list[str]:
    from tests.helpers.sqlite_schema import ALL_SQLITE_TABLES, create_sqlite_tables

    engine = sa.create_engine("sqlite:///:memory:")
    try:
        with engine.begin() as conn:
            create_sqlite_tables(conn, ALL_SQLITE_TABLES)
            return compare_metadata_with_connection(conn, label="sqlite_schema.py")
    finally:
        engine.dispose()


def check_postgres(pg_url: str) -> list[str]:
    engine = sa.create_engine(pg_url)
    try:
        with engine.connect() as conn:
            return compare_metadata_with_connection(conn, label="postgresql")
    finally:
        engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="检查 ORM 与 SQLite/PostgreSQL 结构漂移")
    parser.add_argument("--sqlite", action="store_true", help="校验 tests/helpers/sqlite_schema.py")
    parser.add_argument("--pg-url", default="", help="校验指定 PostgreSQL 连接串（同步 SQLAlchemy URL）")
    args = parser.parse_args()

    if not args.sqlite and not args.pg_url:
        args.sqlite = True

    diffs: list[str] = []
    if args.sqlite:
        diffs.extend(check_sqlite())
    if args.pg_url:
        diffs.extend(check_postgres(args.pg_url))

    if diffs:
        for line in diffs:
            print(line, file=sys.stderr)
        return 1
    print("Schema drift check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
