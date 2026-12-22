"""CI only. Requires a disposable server, empty insurance DB and full Git history."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
SQL = ROOT / "deploy/postgres"
V24 = "763590d7585d355b9d884f2df9e7af4a2f0e5dc8"


def sql(db, body, *, fail=False):
    result = subprocess.run(
        ["psql", "-X", "-qAt", "-1", "-v", "ON_ERROR_STOP=1", "-d", db, "-f", "-"],
        input=body if isinstance(body, bytes) else body.encode(),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if bool(result.returncode) != fail:
        raise RuntimeError(result.stderr.decode(errors="replace")[-2000:] or "Unexpected success")
    return result.stdout


def migrate(db, *args, fail=False):
    env = dict(os.environ, ALEMBIC_DATABASE_URL="postgresql+psycopg:///" + db)
    result = subprocess.run([sys.executable, "-m", "alembic", *args],
                            cwd=ROOT / "agentService", env=env)
    if bool(result.returncode) != fail:
        raise RuntimeError(f"Unexpected migration result: {args}")


def snapshot(db):
    return sql(db, """
    SELECT count(*) FROM product_underwriting_rules WHERE product_id BETWEEN 1 AND 48
        AND occupation_options IS NOT NULL;
    SELECT count(previous_manifest) FROM rag_ingestion_manifest;
    SELECT count(*) FROM agent_audit_logs;
    SELECT count(*) FROM orders;
    SELECT indexname FROM pg_indexes WHERE indexname IN
        ('uk_orders_active_quote_v2','idx_orders_quote_id','idx_orders_plan_item_status') ORDER BY 1;
    SELECT count(*) FROM information_schema.columns WHERE table_schema = current_schema()
        AND table_name = 'users' AND column_name = 'token_version';
    SELECT conname FROM pg_constraint WHERE conname IN
        ('fk_chat_threads_user_id','fk_parent_chunks_product_id') ORDER BY 1;
    """)


def main():
    db = "insurance"
    if sql(db, "SELECT count(*) FROM pg_tables WHERE schemaname='public'").strip() != b"0":
        raise RuntimeError("Expected empty disposable insurance DB")
    files = sorted((SQL / "init").glob("*.sql"))
    for path in files:
        sql(db, path.read_bytes())
    migrate(db, "stamp", "head")
    expected = snapshot(db)
    assert expected.startswith(b"48") and len(expected.splitlines()) == 10, expected
    v25, v26 = [next((SQL / "migrations").glob(f"V{v}__*.sql")).read_bytes() for v in (25, 26)]
    for method in ("sql", "alembic"):
        target = "upgrade_" + uuid4().hex
        subprocess.run(["createdb", target], check=True)
        try:
            migrate(target, "upgrade", "head", fail=True)
            for path in files:
                sql(target, subprocess.check_output(
                    ["git", "show", f"{V24}:{path.relative_to(ROOT).as_posix()}"], cwd=ROOT))
            sql(target, v25)
            sql(target, v26 + b"\nSELECT 1/0;", fail=True)
            assert sql(target, "SELECT to_regclass('agent_audit_logs') IS NULL").strip() == b"t"
            if method == "sql":
                sql(target, v26)
                sql(target, v25)
                sql(target, v26)
                sql(target, next((SQL / "migrations").glob("V27__*.sql")).read_bytes())
                sql(target, next((SQL / "migrations").glob("V28__*.sql")).read_bytes())
            else:
                migrate(target, "stamp", "0001_v25_baseline")
                migrate(target, "upgrade", "head")
            actual = snapshot(target)
            assert actual == expected, (actual, expected)
        finally:
            subprocess.run(["dropdb", target], check=True)


if __name__ == "__main__":
    main()
