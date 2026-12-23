"""Real service calls on independent connections and per-test demo schemas."""
import asyncio
import os
from pathlib import Path
import unittest
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.exceptions import ApplicationError
from app.modules.claim.agent_schemas import AgentClaimUpdate
from app.modules.claim.service import ClaimReviewConflictError
from app.modules.order.schemas import OrderCreate
from app.modules.pricing.service import PricingService, QuoteCreate
from app.usecases.factories import build_claim_service
from app.usecases.order_checkout import OrderCheckoutUseCase
from tests.test_order_checkout_api import _cn_id_for_age

URL = os.getenv("HM_INSURANCE_TEST_POSTGRES_URL")


@unittest.skipUnless(URL, "Requires disposable PostgreSQL")
class TransactionRaces(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        schema = "race_" + uuid4().hex
        engine = create_async_engine(URL, connect_args={"server_settings": {"search_path": schema}})
        self.engine = engine
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            raw = await conn.get_raw_connection()
            for path in sorted((Path(__file__).resolve().parents[3] / "deploy/postgres/init").glob("*.sql")):
                await raw.driver_connection.execute(path.read_text(encoding="utf-8"))

        async def cleanup():
            async with engine.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        self.addAsyncCleanup(cleanup)

    async def race(self, *actions):
        barrier = asyncio.Barrier(len(actions))

        async def run(action):
            async with self.sessions() as session:
                await session.connection()
                await barrier.wait()
                try:
                    return await action(session)
                except ApplicationError as error:
                    return error
        return await asyncio.wait_for(asyncio.gather(*(run(a) for a in actions)), 15)

    async def checkout(self, cancel):
        async with self.sessions() as session:
            before = await session.scalar(text("SELECT count(*) FROM policies"))
            quote = await PricingService(session).create_quote(1, QuoteCreate(product_id=16, answers={
                "plan_code": "standard", "insured.age": 30, "insured.social_security": "yes",
                "coverage.deductible": 10000, "coverage.coverage_amount": 3000000,
            }))
            person = dict(name="林小安", id_no=_cn_id_for_age(30), phone="13800138000")
            order = await OrderCheckoutUseCase(session).create_order(1, OrderCreate(
                quote_id=quote.id, disclosures_accepted=True, holder=person,
                insured=dict(person, relation_to_holder="self"),
                health_disclosure={"has_abnormal": False, "abnormal_items": []},
            ))

        def pay(s):
            return OrderCheckoutUseCase(s).pay_order(1, order.id)

        def stop(s):
            return OrderCheckoutUseCase(s).cancel_order(1, order.id)

        results = await self.race(pay, stop if cancel else pay)
        self.assertEqual(sum(isinstance(x, ApplicationError) for x in results), int(cancel), results)
        async with self.sessions() as session:
            status = await session.scalar(text("SELECT status FROM orders WHERE id=:id"), {"id": order.id})
            count = await session.scalar(text("SELECT count(*) FROM policies")) - before
            self.assertIn((status, count), [("completed", 1)] + ([("cancelled", 0)] if cancel else []))

    async def test_double_payment(self):
        await self.checkout(False)

    async def test_cancel_vs_payment(self):
        await self.checkout(True)

    async def test_review(self):
        async with self.sessions() as session:
            cid, version = (await session.execute(text(
                "SELECT id, updated_at FROM claims WHERE status='reviewing' LIMIT 1"
            ))).one()

        def review(s):
            return build_claim_service(s).update_claim(cid, AgentClaimUpdate(
                expected_updated_at=version, status="rejected", review_note="资料不符",
            ))
        results = await self.race(review, review)
        self.assertEqual(sum(isinstance(x, ClaimReviewConflictError) for x in results), 1, results)
        async with self.sessions() as session:
            self.assertEqual(await session.scalar(text(
                "SELECT count(*) FROM agent_audit_logs WHERE entity_id=:id"
            ), {"id": cid}), 1)

    async def test_publish_restore_and_failed_cleanup(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from unittest.mock import patch, Mock
        from app.rag import pipeline as module
        from app.rag.models import ParentChunk
        from app.rag.repository import ParentChunkRepository

        @asynccontextmanager
        async def store():
            yield Mock()

        product = SimpleNamespace(id=16, clause_name="test.md")
        pipeline = module.RAGPipeline()
        pipeline._input_hash = lambda name: "a" * 64
        pipeline._save_child_chunks = Mock()
        pipeline._vectors_match = Mock(return_value=True)
        async def current():
            async with self.sessions() as session:
                return await ParentChunkRepository(session).published_ids(16)

        with (patch.object(module, "engine", self.engine),
              patch.object(module, "AsyncSessionFactory", self.sessions),
              patch.object(module, "open_vector_store", store)):
            ids = [uuid4(), uuid4()]
            for key in ids:
                parent = ParentChunk(id=key, product_id=16, clause_name="test.md", content="test")
                child = SimpleNamespace(metadata={"parent_id": str(key)})
                pipeline._prepare_chunks = Mock(return_value=([parent], [child], "c"*64))
                await pipeline.ingest(product)
                self.assertEqual(await current(), [str(key)])
            await pipeline.restore_previous(16)
            self.assertEqual(await current(), [str(ids[0])])
            async with self.engine.begin() as writer:
                await writer.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": module.INGESTION_LOCK_ID})
                pending = asyncio.create_task(pipeline.prune_orphan_parents(preview=True))
                await asyncio.sleep(0.1)
                self.assertFalse(pending.done())
            self.assertEqual(await asyncio.wait_for(pending, 5), 0)
            async with self.engine.begin() as conn:
                for table in ("parent_chunks", "rag_ingestion_manifest"):
                    column = "created_at" if table == "parent_chunks" else "updated_at"
                    await conn.execute(text(f"UPDATE {table} SET {column}=now()-interval '48 hours'"))
            self.assertEqual(await pipeline.prune_orphan_parents(preview=True), 1)
            pipeline._delete_vectors = Mock(side_effect=RuntimeError("unavailable"))
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                await pipeline.prune_orphan_parents()
            self.assertEqual(await pipeline.prune_orphan_parents(preview=True), 1)
            pipeline._delete_vectors = Mock()
            pipeline._count_vectors = Mock(return_value=0)
            self.assertEqual(await pipeline.prune_orphan_parents(), 1)
            self.assertEqual(await current(), [str(ids[0])])

    async def test_agent_pages_under_identical_timestamps(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from app.agents import tools

        async with self.engine.begin() as conn:
            await conn.execute(text("""
                INSERT INTO policies (id, user_id, product_id, policy_number, effective_at)
                SELECT gen_random_uuid(), 1, 16, 'TEST-' || i, now() FROM generate_series(1,100) i
            """))
            await conn.execute(text("""
                INSERT INTO claims (id, user_id, claim_number, claim_type, description)
                SELECT gen_random_uuid(), 1, 'TEST-' || i, 'medical', 'test' FROM generate_series(1,100) i
            """))
        from app.agents.dependencies import agent_deps_scope

        runtime = SimpleNamespace(context=SimpleNamespace(user_id=1))
        with agent_deps_scope(session_factory=self.sessions):
            for tool in (tools.list_my_policies, tools.list_my_claims):
                seen = set()
                for page in range(1, 13):
                    result = await tool.coroutine(runtime, page)
                    self.assertLessEqual(len(result["items"]), 10)
                    for item in result["items"]:
                        self.assertNotIn(item["id"], seen)
                        seen.add(item["id"])
                    if not result["has_more"]:
                        break
                self.assertFalse(result["has_more"])
                self.assertGreaterEqual(len(seen), 100)
