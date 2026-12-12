"""export_demo_seed 脚本的 SQL 序列化与 DDL 清洗离线单测。"""

from datetime import datetime, timezone
from decimal import Decimal
import unittest
from uuid import UUID

from scripts.export_demo_seed import (
    escape_pg_estring,
    format_sql_literal,
    sanitize_checkpointer_ddl,
)


class ExportDemoSeedTests(unittest.TestCase):
    def test_sanitize_checkpointer_ddl_removes_concurrently_and_select_1(self):
        ddl = sanitize_checkpointer_ddl(
            [
                "CREATE TABLE IF NOT EXISTS checkpoints (id INT);",
                "SELECT 1;",
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_t ON checkpoints(id)",
            ]
        )
        self.assertEqual(len(ddl), 2)
        self.assertNotIn("CONCURRENTLY", ddl[1].upper())
        self.assertTrue(ddl[1].startswith("CREATE INDEX IF NOT EXISTS idx_t"))
        self.assertTrue(ddl[1].endswith(";"))

    def test_escape_pg_estring_handles_quotes_newlines_and_nul(self):
        escaped = escape_pg_estring("a'b\\c\nd\te")
        self.assertEqual(escaped, r"E'a''b\\c\nd\te'")
        with self.assertRaises(ValueError):
            escape_pg_estring("bad\x00text")

    def test_format_sql_literal_respects_pg_udt_types(self):
        self.assertEqual(format_sql_literal(None, "text"), "NULL")
        self.assertEqual(format_sql_literal(True, "bool"), "TRUE")
        self.assertEqual(format_sql_literal(False, "bool"), "FALSE")
        self.assertEqual(format_sql_literal(6, "int8"), "6")
        self.assertEqual(format_sql_literal(Decimal("185.00"), "numeric"), "185.00")
        self.assertEqual(format_sql_literal(b"\x00\xff", "bytea"), r"E'\\x00ff'::bytea")
        sample_uuid = UUID("10000000-0000-0000-0000-000000000001")
        self.assertEqual(
            format_sql_literal([sample_uuid], "_uuid"),
            "ARRAY['10000000-0000-0000-0000-000000000001'::uuid]::uuid[]",
        )
        self.assertEqual(format_sql_literal([], "_uuid"), "ARRAY[]::uuid[]")
        self.assertEqual(
            format_sql_literal({"k": "v'1"}, "jsonb"),
            r"""E'{"k":"v''1"}'::jsonb""",
        )
        dt = datetime(2026, 12, 12, 13, 36, 0, tzinfo=timezone.utc)
        self.assertEqual(
            format_sql_literal(dt, "timestamptz"),
            "'2026-12-12T13:36:00+00:00'::timestamptz",
        )


if __name__ == "__main__":
    unittest.main()
