"""阶段三 RAG 异步卸载、孤儿父块清理、并发单飞缓存与会话锁限流测试。"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agents import tools
from app.rag.repository import ParentChunkRepository
from tests.helpers.sqlite_schema import create_sqlite_tables


class _SqliteAsyncSession:
    def __init__(self, session: Session) -> None:
        self.session = session

    async def execute(self, statement):
        return self.session.execute(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def scalar(self, statement, params=None):
        return self.session.scalar(statement, params)


class Stage3RagTests(unittest.IsolatedAsyncioTestCase):
    async def test_prune_orphan_parents_keeps_manifest_refs_and_recent_chunks(self):
        engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            create_sqlite_tables(conn, tables=("products",))
            conn.execute(text("""
                CREATE TABLE parent_chunks (
                    id TEXT PRIMARY KEY,
                    product_id INTEGER NOT NULL,
                    clause_name TEXT NOT NULL,
                    section_path TEXT NOT NULL DEFAULT '[]',
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """))
            conn.execute(text("""
                CREATE TABLE rag_ingestion_manifest (
                    product_id INTEGER PRIMARY KEY,
                    content_hash TEXT NOT NULL,
                    input_hash TEXT,
                    parent_counts TEXT NOT NULL
                )
            """))
            conn.execute(
                text(
                    "INSERT INTO products (id, name, clause_name, category, insurer, status) "
                    "VALUES (1, '医疗险', 'a.md', 'medical', '安康保险', 'active')"
                )
            )
            active_id = uuid4()
            old_orphan_id = uuid4()
            fresh_orphan_id = uuid4()
            old_ts = (datetime.now(timezone.utc) - timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S")
            fresh_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
            for pid, ts in (
                (active_id, old_ts),
                (old_orphan_id, old_ts),
                (fresh_orphan_id, fresh_ts),
            ):
                conn.execute(
                    text(
                        "INSERT INTO parent_chunks (id, product_id, clause_name, section_path, content, created_at) "
                        "VALUES (:id, 1, 'a.md', '[]', '内容', :ts)"
                    ),
                    {"id": pid.hex, "ts": ts},
                )
            conn.execute(
                text(
                    "INSERT INTO rag_ingestion_manifest (product_id, content_hash, input_hash, parent_counts) "
                    "VALUES (1, 'c1', 'i1', :counts)"
                ),
                {"counts": json.dumps({str(active_id): 1})},
            )

        with Session(engine) as sync_sess:
            repo = ParentChunkRepository(_SqliteAsyncSession(sync_sess))
            self.assertEqual(await repo.published_ids(999), [])
            with self.assertRaises(ValueError):
                await repo.prune_orphan_parents(older_than_hours=0)
            with self.assertRaises(ValueError):
                await repo.prune_orphan_parents(product_ids=[2])
            self.assertEqual(await repo.prune_orphan_parents(preview=True), 1)
            deleted = await repo.prune_orphan_parents(older_than_hours=24, product_ids=[1])
            sync_sess.commit()
            remaining = [
                row[0]
                for row in sync_sess.execute(text("SELECT id FROM parent_chunks")).all()
            ]

        self.assertEqual(deleted, 1)
        self.assertEqual(set(remaining), {active_id.hex, fresh_orphan_id.hex})

    async def test_product_name_cache_single_flight_prevents_stampede(self):
        tools.clear_product_name_cache()
        self.addCleanup(tools.clear_product_name_cache)
        db_calls = 0

        class FakeProductService:
            def __init__(self, session) -> None:
                pass

            async def list_products(self):
                nonlocal db_calls
                db_calls += 1
                await asyncio.sleep(0.02)
                return [
                    SimpleNamespace(
                        id=1,
                        name="尊享医疗险",
                        clause_name="med.md",
                        insurer="安康",
                        category="medical",
                        status="active",
                    )
                ]

        class DummySessionCtx:
            async def __aenter__(self):
                return SimpleNamespace()

            async def __aexit__(self, *args):
                return False

        with (
            patch.object(tools, "AsyncSessionFactory", DummySessionCtx),
            patch.object(tools, "_DEFAULT_SESSION_FACTORY", DummySessionCtx),
            patch.object(tools, "ProductService", FakeProductService),
            patch.object(tools, "_DEFAULT_PRODUCT_SERVICE", FakeProductService),
        ):
            results = await asyncio.gather(
                tools._load_active_products_for_resolution(),
                tools._load_active_products_for_resolution(),
                tools._load_active_products_for_resolution(),
            )

        self.assertEqual(db_calls, 1)
        self.assertTrue(all(len(batch) == 1 for batch in results))


if __name__ == "__main__":
    unittest.main()
