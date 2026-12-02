"""Opt-in PostgreSQL revision/locking acceptance tests in disposable private schemas.

Set CLAUSE_REVISION_TEST_DSN to an explicit psycopg PostgreSQL URL. No business
database configuration is used. Every test creates and drops its own schema.
"""

import asyncio
from functools import partial
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4


TEST_DSN = os.environ.get("CLAUSE_REVISION_TEST_DSN")

if TEST_DSN:
    import psycopg
    from psycopg import sql
    from sqlalchemy import select, text
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.agents.evidence import source_content_hash, source_snapshot
    from app.agents.source_reuse import refresh_reusable_sources, verify_current_evidence_sources
    from app.modules.product.models import Product
    from app.rag.models import ClauseRevision, ParentChunk
    from app.rag.repository import ParentChunkRepository
    from app.rag.pdf_provenance import archived_pdf_path, extract_pdf_pages
    from tests.test_pdf_provenance import make_pdf


@unittest.skipUnless(TEST_DSN, "set CLAUSE_REVISION_TEST_DSN for isolated PostgreSQL acceptance tests")
class RevisionDatabaseTests(unittest.IsolatedAsyncioTestCase):
    def _setupAsyncioRunner(self):
        # Python 3.12 unittest has no public loop_factory hook. Keep psycopg's
        # selector-loop requirement local to these tests, including on Windows.
        self._asyncioRunner = asyncio.Runner(debug=True, loop_factory=asyncio.SelectorEventLoop)

    async def asyncSetUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cache = Path(self.temp.name) / "cache"
        archive_patch = patch("app.agents.source_reuse.archived_pdf_path",
                              side_effect=partial(archived_pdf_path, cache_dir=self.cache))
        archive_patch.start()
        self.addCleanup(archive_patch.stop)
        self.schema = "test_clause_revision_" + uuid4().hex
        self.tasks = []
        self.engine = None
        self.admin = await psycopg.AsyncConnection.connect(TEST_DSN, autocommit=True)
        self.addAsyncCleanup(self._clean_database)
        await self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        await self.admin.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))

        root = Path(__file__).resolve().parents[2]
        init = root / "deploy" / "postgres" / "init"
        migrations = root / "deploy" / "postgres" / "migrations"
        # Keep the owning DDL's actual column types, defaults and constraints.
        # Only the two pre-migration tables needed by V17 are extracted.
        for filename, table in (("01-init-biz-schema.sql", "products"),
                                ("02-init-agent-schema.sql", "parent_chunks")):
            source = (init / filename).read_text(encoding="utf-8")
            match = re.search(
                rf"^CREATE TABLE IF NOT EXISTS {table} \(.*?^\);",
                source, re.MULTILINE | re.DOTALL,
            )
            self.assertIsNotNone(match, f"owning DDL for {table} was not found")
            await self.admin.execute(match.group(0))
        await self.admin.execute((migrations / "V17__active_clause_revisions.sql").read_text(encoding="utf-8"))
        # Exercise the upgrade twice: repeated application must preserve data.
        for _ in range(2):
            await self.admin.execute((migrations / "V18__pdf_original_provenance.sql").read_text(encoding="utf-8"))
        await self.admin.execute(
            "CREATE TABLE confirmation_audit (id UUID PRIMARY KEY, product_id BIGINT NOT NULL, revision_id UUID NOT NULL)"
        )
        await self.admin.execute(
            "INSERT INTO products (id, name, clause_name, category, insurer) VALUES "
            "(1, '测试医疗险', 'medical.pdf', 'medical', '测试保险公司'), "
            "(2, '另一医疗险', 'other.pdf', 'medical', '测试保险公司')"
        )
        self.engine = create_async_engine(
            make_url(TEST_DSN).set(drivername="postgresql+psycopg"),
            isolation_level="READ COMMITTED",
            connect_args={"options": f"-c search_path={self.schema} -c lock_timeout=8000 -c statement_timeout=12000"},
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def _clean_database(self):
        for task in self.tasks:
            if not task.done():
                task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.engine is not None:
            await self.engine.dispose()
        try:
            await self.admin.rollback()
            # This exact generated identifier is the only schema ever dropped.
            await self.admin.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(self.schema)))
        finally:
            await self.admin.close()

    async def prepare(self, *, product_id=1, content="Waiting period 90 days; renewal requires review.",
                      clause_name="medical.pdf", parent_count=1):
        revision_id = uuid4()
        source = Path(self.temp.name) / f"{revision_id}.pdf"
        pdf_bytes = make_pdf([content])
        source.write_bytes(pdf_bytes)
        document = extract_pdf_pages(source, expected_sha256=sha256(pdf_bytes).hexdigest(),
                                     cache_dir=self.cache)
        page = document.pages[0]
        revision = ClauseRevision(
            id=revision_id, product_id=product_id, clause_name=clause_name,
            source_sha256=document.source_sha256,
            content_sha256=sha256(json.dumps([(page.number, page.text_sha256)],
                                            separators=(",", ":")).encode()).hexdigest(),
            parent_count=parent_count, child_count=1,
            provenance_version="pdf_text_v1", extractor_version=document.extractor_version,
            page_count=parent_count,
        )
        parent = ParentChunk(
            id=uuid4(), product_id=product_id, revision_id=revision_id,
            clause_name=clause_name, section_path=["等待期"], content=page.text,
            source_sha256=document.source_sha256, page_number=page.number,
            page_text_sha256=page.text_sha256, provenance_version="pdf_text_v1",
            extractor_version=document.extractor_version,
        )
        async with self.sessions() as session:
            session.add(revision)
            await session.flush()
            session.add(parent)
            await session.commit()
        return revision, parent

    async def publish(self, revision, *, expected=None, session=None):
        if session is not None:
            await ParentChunkRepository(session).publish_revision(
                revision.product_id, revision.id, expected_active_revision_id=expected,
                clause_name=revision.clause_name,
            )
            return
        async with self.sessions() as owned:
            await self.publish(revision, expected=expected, session=owned)
            await owned.commit()

    async def active_revision(self, product_id=1):
        async with self.sessions() as session:
            return await session.scalar(select(Product.active_clause_revision_id).where(Product.id == product_id))

    async def reusable(self, parent):
        return await refresh_reusable_sources(
            {"ref-old": source_snapshot(parent)}, [parent.product_id], session_factory=self.sessions,
        )

    def background(self, coroutine):
        task = asyncio.create_task(coroutine)
        self.tasks.append(task)
        return task

    async def backend_pid(self, session):
        return await session.scalar(text("SELECT pg_backend_pid()"))

    async def wait_for_lock(self, task, *, waiter, blocker):
        # Observe a real PostgreSQL blocker rather than relying on elapsed time.
        async with asyncio.timeout(5):
            while True:
                if task.done():
                    task.result()
                    self.fail("the competing transaction finished without waiting for the product lock")
                cursor = await self.admin.execute(
                    "SELECT wait_event_type, pg_blocking_pids(pid) FROM pg_stat_activity WHERE pid = %s",
                    (waiter,),
                )
                state = await cursor.fetchone()
                if state is not None and blocker in state[1]:
                    self.assertEqual(state[0], "Lock")
                    return
                await asyncio.sleep(0.01)

    async def test_prepared_revision_is_historical_until_it_is_published(self):
        _, parent = await self.prepare()
        async with self.sessions() as session:
            repository = ParentChunkRepository(session)
            historical = await repository.list_by_ids([str(parent.id)])
            self.assertEqual([row.id for row in historical], [parent.id])
            self.assertEqual(await repository.list_current_by_ids([str(parent.id)]), [])
            self.assertEqual(await repository.list_active_parent_ids(1), [])
        self.assertEqual(await self.reusable(parent), {})
        with self.assertRaisesRegex(ValueError, "重新研究"):
            await verify_current_evidence_sources(
                {"ref-prepared": source_snapshot(parent)}, session_factory=self.sessions,
            )

    async def test_published_parent_is_current_and_can_be_reused(self):
        revision, parent = await self.prepare()
        await self.publish(revision)
        async with self.sessions() as session:
            repository = ParentChunkRepository(session)
            current = await repository.list_current_by_ids([str(parent.id)], lock_products=True)
            self.assertEqual([row.id for row in current], [parent.id])
            self.assertEqual(await repository.list_active_parent_ids(1), [str(parent.id)])
        reused = await self.reusable(parent)
        self.assertEqual(reused["ref-old"]["revision_id"], str(revision.id))
        self.assertTrue(reused["ref-old"]["reused"])

    async def test_legacy_active_rows_remain_historical_and_cannot_be_published(self):
        revision_id, parent_id = uuid4(), uuid4()
        async with self.sessions() as session:
            session.add(ClauseRevision(id=revision_id, product_id=1, clause_name="medical.pdf",
                                       source_sha256="a" * 64, content_sha256="b" * 64,
                                       parent_count=1, child_count=1))
            await session.flush()
            session.add(ParentChunk(id=parent_id, product_id=1, revision_id=revision_id,
                                    clause_name="medical.pdf", section_path=[], content="Legacy rewritten text."))
            await session.commit()
            await session.execute(text("UPDATE products SET active_clause_revision_id = :id WHERE id = 1"),
                                  {"id": revision_id})
            await session.commit()
            repository = ParentChunkRepository(session)
            self.assertEqual(len(await repository.list_by_ids([str(parent_id)])), 1)
            self.assertEqual(await repository.list_active_parent_ids(1), [])
            self.assertEqual(await repository.list_current_by_ids([str(parent_id)]), [])
            with self.assertRaisesRegex(ValueError, "原文溯源"):
                await repository.publish_revision(1, revision_id, expected_active_revision_id=revision_id,
                                                  clause_name="medical.pdf")

    async def test_repeated_v18_upgrade_preserves_actual_preprovenance_rows_and_pointer(self):
        # Recreate the V17-only shape inside this test's disposable private schema.
        await self.admin.execute(
            "ALTER TABLE parent_chunks DROP COLUMN source_sha256, DROP COLUMN page_number, "
            "DROP COLUMN page_text_sha256, DROP COLUMN provenance_version, DROP COLUMN extractor_version")
        await self.admin.execute(
            "ALTER TABLE clause_revisions DROP COLUMN provenance_version, DROP COLUMN extractor_version, "
            "DROP COLUMN page_count")
        revision_id, parent_id = uuid4(), uuid4()
        await self.admin.execute(
            "INSERT INTO clause_revisions (id, product_id, clause_name, source_sha256, content_sha256, parent_count, child_count) "
            "VALUES (%s, 1, 'medical.pdf', %s, %s, 1, 1)", (revision_id, "a" * 64, "b" * 64))
        await self.admin.execute(
            "INSERT INTO parent_chunks (id, product_id, revision_id, clause_name, content) "
            "VALUES (%s, 1, %s, 'medical.pdf', 'Legacy original content stays unchanged')", (parent_id, revision_id))
        await self.admin.execute("UPDATE products SET active_clause_revision_id = %s WHERE id = 1", (revision_id,))
        migration = (Path(__file__).resolve().parents[2] / "deploy/postgres/migrations/V18__pdf_original_provenance.sql").read_text(encoding="utf-8")
        await self.admin.execute(migration)
        await self.admin.execute(migration)
        cursor = await self.admin.execute(
            "SELECT p.active_clause_revision_id, c.content, c.page_number, c.source_sha256, r.provenance_version "
            "FROM products p JOIN parent_chunks c ON c.product_id = p.id "
            "JOIN clause_revisions r ON r.id = c.revision_id WHERE c.id = %s", (parent_id,))
        self.assertEqual(await cursor.fetchone(),
                         (revision_id, "Legacy original content stays unchanged", None, None, None))
        async with self.sessions() as session:
            self.assertEqual(await ParentChunkRepository(session).list_active_parent_ids(1), [])

    async def test_fresh_initialization_matches_upgraded_provenance_constraints(self):
        root = Path(__file__).resolve().parents[2] / "deploy/postgres/init"
        fresh = self.schema + "_fresh"
        await self.admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(fresh)))
        try:
            async def constraints(schema):
                await self.admin.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
                cursor = await self.admin.execute(
                    "SELECT c.relname, k.conname, pg_get_constraintdef(k.oid) "
                    "FROM pg_constraint k JOIN pg_class c ON c.oid = k.conrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = %s AND c.relname IN ('products', 'clause_revisions', 'parent_chunks') "
                    "ORDER BY c.relname, k.conname", (schema,))
                return await cursor.fetchall()

            upgraded = await constraints(self.schema)
            await self.admin.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(fresh)))
            business = (root / "01-init-biz-schema.sql").read_text(encoding="utf-8")
            create_products = re.search(r"^CREATE TABLE IF NOT EXISTS products \(.*?^\);",
                                        business, re.MULTILINE | re.DOTALL).group(0)
            await self.admin.execute(create_products)
            initialization = (root / "02-init-agent-schema.sql").read_text(encoding="utf-8")
            await self.admin.execute(initialization)
            await self.admin.execute(initialization)
            self.assertEqual(await constraints(fresh), upgraded)
        finally:
            await self.admin.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
            await self.admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(fresh)))

    async def test_missing_and_corrupt_archives_cannot_be_reused_or_confirmed(self):
        revision, parent = await self.prepare()
        await self.publish(revision)
        archive = archived_pdf_path(parent.source_sha256, cache_dir=self.cache)
        original = archive.read_bytes()
        archive.unlink()
        for damaged in (None, b"altered PDF bytes"):
            with self.subTest(archive=damaged):
                if damaged is not None:
                    archive.write_bytes(damaged)
                self.assertEqual(await self.reusable(parent), {})
                with self.assertRaisesRegex(ValueError, "PDF归档"):
                    await verify_current_evidence_sources({"ref": source_snapshot(parent)},
                                                          session_factory=self.sessions)
        archive.write_bytes(original)
        self.assertIn("ref-old", await self.reusable(parent))

    async def test_other_pdf_or_out_of_range_page_cannot_publish_or_be_current(self):
        old, _ = await self.prepare()
        await self.publish(old)
        for field, value in (("source_sha256", "f" * 64), ("page_number", 2)):
            with self.subTest(field=field):
                revision, parent = await self.prepare()
                async with self.sessions() as session:
                    await session.execute(text(f"UPDATE parent_chunks SET {field} = :value WHERE id = :id"),
                                          {"value": value, "id": parent.id})
                    await session.commit()
                    with self.assertRaises(ValueError):
                        await self.publish(revision, expected=old.id, session=session)
                    await session.rollback()
                    self.assertEqual(await self.active_revision(), old.id)
                    # Model a retained old pointer without trusting its page metadata.
                    await session.execute(text("UPDATE products SET active_clause_revision_id = :id WHERE id = 1"),
                                          {"id": revision.id})
                    await session.commit()
                    repository = ParentChunkRepository(session)
                    self.assertEqual(await repository.list_active_parent_ids(1), [])
                    self.assertEqual(await repository.list_current_by_ids([str(parent.id)]), [])
                    await session.execute(text("UPDATE products SET active_clause_revision_id = :id WHERE id = 1"),
                                          {"id": old.id})
                    await session.commit()

    async def test_content_hash_is_rechecked_after_an_identity_map_read(self):
        revision, parent = await self.prepare()
        await self.publish(revision)
        async with self.sessions() as session:
            cached = await session.get(ParentChunk, parent.id)
            self.assertEqual(cached.content, parent.content)
            await self.admin.execute("UPDATE parent_chunks SET content = 'Altered original text' WHERE id = %s",
                                     (parent.id,))
            repository = ParentChunkRepository(session)
            self.assertEqual(await repository.list_current_by_ids([str(parent.id)]), [])
            self.assertEqual(await repository.list_active_parent_ids(1), [])

    async def test_manifest_mismatch_cannot_replace_old_active_revision(self):
        old, _ = await self.prepare()
        await self.publish(old)
        revision, _ = await self.prepare()
        await self.admin.execute("UPDATE clause_revisions SET content_sha256 = %s WHERE id = %s",
                                 ("f" * 64, revision.id))
        with self.assertRaisesRegex(ValueError, "清单摘要"):
            await self.publish(revision, expected=old.id)
        self.assertEqual(await self.active_revision(), old.id)

    async def test_database_rejects_partial_identity_invalid_protocol_and_duplicate_pages(self):
        revision, parent = await self.prepare()
        for statement, constraint in (
            ("UPDATE parent_chunks SET page_text_sha256 = NULL WHERE id = :id", "chk_parent_chunk_pdf_provenance"),
            ("UPDATE parent_chunks SET page_number = 0 WHERE id = :id", "chk_parent_chunk_pdf_provenance"),
            ("UPDATE parent_chunks SET provenance_version = 'llm' WHERE id = :id", "chk_parent_chunk_pdf_provenance"),
            ("UPDATE clause_revisions SET extractor_version = NULL WHERE id = :id", "chk_clause_revision_pdf_provenance"),
        ):
            with self.subTest(constraint=constraint, statement=statement):
                async with self.sessions() as session:
                    with self.assertRaises(IntegrityError) as raised:
                        await session.execute(text(statement), {"id": revision.id if "clause_revisions" in statement else parent.id})
                    self.assertEqual(raised.exception.orig.diag.constraint_name, constraint)
        async with self.sessions() as session:
            values = {column.name: getattr(parent, column.name) for column in ParentChunk.__table__.columns
                      if column.name not in ("id", "created_at")}
            session.add(ParentChunk(id=uuid4(), **values))
            with self.assertRaises(IntegrityError) as raised:
                await session.flush()
            self.assertEqual(raised.exception.orig.diag.constraint_name, "uq_parent_chunks_revision_page")

    async def test_new_publication_rejects_unchanged_old_parent_and_content_hash(self):
        old, parent = await self.prepare()
        await self.publish(old)
        old_snapshot = source_snapshot(parent)
        new, replacement = await self.prepare(content=parent.content)
        self.assertEqual(source_content_hash(replacement), old_snapshot["content_hash"])
        await self.publish(new, expected=old.id)
        async with self.sessions() as session:
            historical = await ParentChunkRepository(session).list_by_ids([str(parent.id)])
            self.assertEqual(source_snapshot(historical[0]), old_snapshot)
        self.assertEqual(await self.reusable(parent), {})
        with self.assertRaisesRegex(ValueError, "重新研究"):
            await verify_current_evidence_sources({"ref-old": old_snapshot}, session_factory=self.sessions)

    async def test_incomplete_publication_failure_preserves_reusable_old_revision(self):
        old, parent = await self.prepare()
        await self.publish(old)
        incomplete, _ = await self.prepare(parent_count=2)
        async with self.sessions() as session:
            with self.assertRaisesRegex(ValueError, "父块数量"):
                await self.publish(incomplete, expected=old.id, session=session)
            await session.rollback()
        self.assertEqual(await self.active_revision(), old.id)
        self.assertEqual((await self.reusable(parent))["ref-old"]["revision_id"], str(old.id))

    async def test_publication_rollback_preserves_the_previously_active_revision(self):
        old, parent = await self.prepare()
        await self.publish(old)
        new, _ = await self.prepare(content="New waiting period: 30 days.")
        async with self.sessions() as session:
            await self.publish(new, expected=old.id, session=session)
            await session.rollback()
        self.assertEqual(await self.active_revision(), old.id)
        self.assertEqual((await self.reusable(parent))["ref-old"]["revision_id"], str(old.id))

    async def test_product_pointer_foreign_key_rejects_another_products_revision(self):
        revision, _ = await self.prepare()
        async with self.sessions() as session:
            with self.assertRaises(IntegrityError) as raised:
                await session.execute(text(
                    "UPDATE products SET active_clause_revision_id = :revision WHERE id = 2"
                ), {"revision": revision.id})
            self.assertEqual(raised.exception.orig.sqlstate, "23503")
            self.assertEqual(raised.exception.orig.diag.constraint_name, "fk_products_active_clause_revision")
            await session.rollback()
        self.assertIsNone(await self.active_revision(2))

    async def test_parent_foreign_key_rejects_another_products_revision(self):
        revision, _ = await self.prepare()
        async with self.sessions() as session:
            session.add(ParentChunk(
                id=uuid4(), product_id=2, revision_id=revision.id, clause_name="other.pdf",
                section_path=[], content="跨产品伪造父块",
            ))
            with self.assertRaises(IntegrityError) as raised:
                await session.flush()
            self.assertEqual(raised.exception.orig.sqlstate, "23503")
            self.assertEqual(raised.exception.orig.diag.constraint_name, "fk_parent_chunks_revision_product")
            await session.rollback()

    async def test_compare_and_swap_cannot_publish_an_outdated_import_over_a_new_revision(self):
        old, _ = await self.prepare()
        await self.publish(old)
        winner, winner_parent = await self.prepare(content="Winning new revision.")
        stale, _ = await self.prepare(content="Stale later import.")
        async with self.sessions() as session:
            # Keep a stale identity-map row alive as an importer would. The
            # locked CAS read must refresh it before comparing the pointer.
            cached_product = await session.get(Product, 1)
            self.assertEqual(cached_product.active_clause_revision_id, old.id)
            await self.publish(winner, expected=old.id)
            with self.assertRaisesRegex(ValueError, "生效条款版本已变化"):
                await self.publish(stale, expected=old.id, session=session)
            await session.rollback()
        self.assertEqual(await self.active_revision(), winner.id)
        async with self.sessions() as session:
            self.assertEqual(await ParentChunkRepository(session).list_active_parent_ids(1), [str(winner_parent.id)])

    async def test_confirmation_product_lock_blocks_publication_until_save_transaction_commits(self):
        old, parent = await self.prepare()
        await self.publish(old)
        new, _ = await self.prepare(content="Publish only after save commits.")
        started = asyncio.Event()
        async with self.sessions() as save, self.sessions() as publisher:
            save_pid, publish_pid = await self.backend_pid(save), await self.backend_pid(publisher)
            self.assertNotEqual(save_pid, publish_pid)
            await verify_current_evidence_sources(
                {"ref-old": source_snapshot(parent)}, session=save, lock_products=True,
            )

            async def publish_after_lock():
                started.set()
                await self.publish(new, expected=old.id, session=publisher)
                await publisher.commit()

            task = self.background(publish_after_lock())
            await asyncio.wait_for(started.wait(), timeout=2)
            try:
                await self.wait_for_lock(task, waiter=publish_pid, blocker=save_pid)
                audit_id = uuid4()
                await save.execute(text(
                    "INSERT INTO confirmation_audit (id, product_id, revision_id) VALUES (:id, 1, :revision)"
                ), {"id": audit_id, "revision": old.id})
                cursor = await self.admin.execute("SELECT count(*) FROM confirmation_audit")
                self.assertEqual((await cursor.fetchone())[0], 0)
                await save.commit()
                await asyncio.wait_for(task, timeout=5)
            finally:
                await save.rollback()
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(await self.active_revision(), new.id)
        cursor = await self.admin.execute("SELECT product_id, revision_id FROM confirmation_audit")
        self.assertEqual(await cursor.fetchall(), [(1, old.id)])

    async def test_publisher_commit_before_verification_rejects_old_evidence_in_existing_session(self):
        old, parent = await self.prepare()
        await self.publish(old)
        new, _ = await self.prepare(content="New published revision.")
        async with self.sessions() as save:
            cached_product = await save.get(Product, 1)
            self.assertEqual(cached_product.active_clause_revision_id, old.id)
            await self.publish(new, expected=old.id)
            with self.assertRaisesRegex(ValueError, "重新研究"):
                await verify_current_evidence_sources(
                    {"ref-old": source_snapshot(parent)}, session=save, lock_products=True,
                )

    async def test_waiting_verifier_reads_fresh_revision_after_publisher_commits(self):
        old, parent = await self.prepare()
        await self.publish(old)
        new, _ = await self.prepare(content="Published while verification was waiting.")
        started = asyncio.Event()
        async with self.sessions() as publisher, self.sessions() as save:
            publish_pid, save_pid = await self.backend_pid(publisher), await self.backend_pid(save)
            self.assertNotEqual(publish_pid, save_pid)
            # The reader has already observed the old row in this transaction.
            cached_product = await save.get(Product, 1)
            self.assertEqual(cached_product.active_clause_revision_id, old.id)
            await self.publish(new, expected=old.id, session=publisher)

            async def verify_after_lock():
                started.set()
                await verify_current_evidence_sources(
                    {"ref-old": source_snapshot(parent)}, session=save, lock_products=True,
                )

            task = self.background(verify_after_lock())
            await asyncio.wait_for(started.wait(), timeout=2)
            try:
                await self.wait_for_lock(task, waiter=save_pid, blocker=publish_pid)
                await publisher.commit()
                with self.assertRaisesRegex(ValueError, "重新研究"):
                    await asyncio.wait_for(task, timeout=5)
            finally:
                await publisher.rollback()
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
