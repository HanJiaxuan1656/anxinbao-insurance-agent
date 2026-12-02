"""Source reuse reloads authoritative chunks instead of trusting cached prose."""

import copy
import hashlib
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID
from pathlib import Path

from app.agents import source_reuse
from app.agents.evidence import source_content_hash, source_snapshot


def chunk(number=1, *, product_id=11, content="等待期为九十日，续保须审核。", **changes):
    pdf_bytes = f'offline fixture PDF for product {product_id}'.encode('utf-8')
    values = {
        "id": UUID(int=number),
        "revision_id": UUID(int=1000 + product_id),
        "product_id": product_id,
        "clause_name": "医疗保险条款",
        "section_path": ["保险责任", "等待期"],
        "content": content,
        "source_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "page_number": 1,
        "page_text_sha256": hashlib.sha256(content.encode('utf-8')).hexdigest(),
        "provenance_version": "pdf_text_v1",
        "extractor_version": "pypdf:7.0.1",
    }
    values.update(changes)
    return SimpleNamespace(**values)


def source(number=1, **changes):
    return source_snapshot(chunk(number, **changes))


class BoundedSourceCacheTests(unittest.TestCase):
    def test_legacy_or_malformed_chunk_identity_is_not_retained(self):
        valid = source()
        candidates = {
            "ref-valid": valid,
            "ref-legacy": {"product_id": 11, "content": "旧格式来源"},
            "ref-no-version": {key: value for key, value in valid.items() if key != "content_hash"},
            "ref-no-id": {key: value for key, value in valid.items() if key != "chunk_id"},
            "ref-no-revision": {key: value for key, value in valid.items() if key != "revision_id"},
            "ref-invalid-revision": dict(valid, revision_id="not-a-uuid"),
            "ref-compact-revision": dict(valid, revision_id=UUID(int=1011).hex),
            "ref-braced-revision": dict(valid, revision_id="{" + str(UUID(int=1011)) + "}"),
            "ref-invalid-id": dict(valid, chunk_id="not-a-uuid"),
            "ref-compact-id": dict(valid, chunk_id=UUID(valid["chunk_id"]).hex),
            "ref-braced-id": dict(valid, chunk_id="{" + valid["chunk_id"] + "}"),
            "ref-object": None,
        }
        self.assertEqual(source_reuse.bounded_source_cache(None, candidates), {"ref-valid": valid})

    def test_forged_or_stale_content_hash_is_not_retained(self):
        valid = source()
        candidates = {"ref-valid": valid, "ref-forged": dict(valid, content_hash="0" * 64)}
        for field, changed in (
            ("content", valid["content"] + "但有例外"),
            ("product_id", 22),
            ("clause_name", "另一条款"),
            ("section_path", ["责任免除"]),
            ("source_sha256", "f" * 64),
            ("page_number", 2),
            ("page_text_sha256", "e" * 64),
            ("provenance_version", "llm_summary"),
            ("extractor_version", "llm:1"),
        ):
            candidates["ref-stale-" + field] = dict(valid, **{field: changed})
        self.assertEqual(source_reuse.bounded_source_cache(candidates, {}), {"ref-valid": valid})

    def test_legacy_identity_with_recomputed_content_hash_is_not_evidence_cache(self):
        legacy = {key: value for key, value in source().items() if key not in (
            'source_sha256', 'page_number', 'page_text_sha256', 'provenance_version', 'extractor_version')}
        legacy['content_hash'] = source_content_hash(legacy)
        self.assertEqual(source_reuse.bounded_source_cache(None, {'ref-legacy': legacy}), {})

    def test_only_the_forty_most_recently_updated_sources_are_retained(self):
        previous = {f"ref-{number}": source(number) for number in range(1, 46)}
        refreshed = dict(previous["ref-1"])
        result = source_reuse.bounded_source_cache(previous, {"ref-1": refreshed, "ref-46": source(46)})
        self.assertEqual(list(result), [f"ref-{number}" for number in range(8, 46)] + ["ref-1", "ref-46"])
        self.assertEqual(len(result), 40)

    def test_cache_merge_does_not_mutate_inputs_or_share_nested_values(self):
        previous, additions = {"ref-old": source()}, {"ref-new": source(2)}
        before = copy.deepcopy((previous, additions))
        result = source_reuse.bounded_source_cache(previous, additions)
        self.assertEqual((previous, additions), before)
        result["ref-old"]["section_path"].append("更改结果")
        result["ref-new"]["section_path"].append("更改结果")
        self.assertEqual((previous, additions), before)

    def test_invalid_replacement_cannot_leave_an_older_source_under_the_same_reference(self):
        result = source_reuse.bounded_source_cache(
            {"ref-replaced": source()},
            {"ref-replaced": {"product_id": 11, "content": "未定位的新版本"}},
        )
        self.assertEqual(result, {})


class RefreshReusableSourcesTests(unittest.IsolatedAsyncioTestCase):
    def database(self, rows=(), *, error=None):
        state = SimpleNamespace(factory_calls=0, closed=0, requested_ids=[], sessions=[], locks=[])
        session = object()
        state.archives, state.archive_calls, state.original_pages = {}, [], {}
        for row in rows:
            pdf_bytes = f'offline fixture PDF for product {row.product_id}'.encode('utf-8')
            digest = hashlib.sha256(pdf_bytes).hexdigest()
            state.archives[digest] = pdf_bytes
            state.original_pages[(row.source_sha256, row.page_number)] = (row.content, row.page_text_sha256)

        def archived_pdf_path(digest):
            state.archive_calls.append(digest)
            data = state.archives.get(digest)
            if data is None or hashlib.sha256(data).hexdigest() != digest:
                raise ValueError('PDF archive missing or tampered')
            return Path('offline-archive') / f'{digest}.pdf'

        state.archived_pdf_path = archived_pdf_path

        @asynccontextmanager
        async def sessions():
            state.factory_calls += 1
            try:
                yield session
            finally:
                state.closed += 1

        class Repository:
            def __init__(self, supplied_session):
                state.sessions.append(supplied_session)

            async def list_by_ids(self, ids):
                state.requested_ids.append(list(ids))
                if error is not None:
                    raise error
                return [row for row in rows
                        if state.original_pages.get((row.source_sha256, row.page_number))
                        == (row.content, row.page_text_sha256)]

            async def list_current_by_ids(self, ids, *, lock_products=False):
                state.locks.append(lock_products)
                return await self.list_by_ids(ids)

        state.factory, state.repository, state.session = sessions, Repository, session
        return state

    async def refresh(self, cache, product_ids, db):
        with (patch.object(source_reuse, "AsyncSessionFactory", db.factory),
              patch.object(source_reuse, "ParentChunkRepository", db.repository),
              patch.object(source_reuse, "archived_pdf_path", db.archived_pdf_path)):
            return await source_reuse.refresh_reusable_sources(cache, product_ids)

    async def test_exact_full_chunk_is_reloaded_and_returned_under_its_original_reference(self):
        row = chunk(content="完整条款" * 2000 + "末尾仍属于证据")
        cached = source_snapshot(row)
        cached["cached_only_metadata"] = {"review_approval": "must-not-reuse"}
        db = self.database([row])
        result = await self.refresh({"ref-original": cached, "ref-other-product": source(2, product_id=22)}, [11], db)
        expected = source_snapshot(row)
        expected["reused"] = True
        self.assertEqual(result, {"ref-original": expected})
        self.assertEqual(db.requested_ids, [[str(row.id)]])
        self.assertEqual(db.sessions, [db.session])
        self.assertEqual(db.closed, 1)

    async def test_deleted_or_changed_chunk_is_not_reused(self):
        original = source()
        cases = {
            "deleted": [],
            "content": [chunk(content="等待期已调整为三十日。")],
            "clause": [chunk(clause_name="已更正的条款")],
            "section": [chunk(section_path=["续保"])],
            "product": [chunk(product_id=22)],
            "identity": [chunk(2)],
            "revision": [chunk(revision_id=UUID(int=2022))],
            "pdf": [chunk(source_sha256='f' * 64)],
            "page": [chunk(page_number=2)],
        }
        for name, rows in cases.items():
            with self.subTest(name=name):
                db = self.database(rows)
                self.assertEqual(await self.refresh({"ref-old": original}, [11], db), {})
                self.assertEqual(db.requested_ids, [[original["chunk_id"]]])

    async def test_missing_or_tampered_archive_is_not_reused(self):
        for data in (None, b'tampered archive'):
            with self.subTest(data=data):
                db = self.database([chunk()])
                if data is None:
                    db.archives.clear()
                else:
                    db.archives[next(iter(db.archives))] = data
                self.assertEqual(await self.refresh({'ref-original': source()}, [11], db), {})

    async def test_cached_pdf_or_page_tampering_with_recomputed_hash_is_not_reused(self):
        for changes in (dict(source_sha256='f' * 64), dict(page_number=2)):
            with self.subTest(changes=changes):
                forged = source(**changes)
                self.assertEqual(await self.refresh({'ref-original': forged}, [11], self.database([chunk()])), {})

    async def test_failed_publication_preserves_the_still_current_revision_for_reuse(self):
        current = chunk()
        # A failed replacement is absent from the repository's active revision.
        # The old row is unchanged and remains the only current authoritative row.
        db = self.database([current])
        result = await self.refresh({"ref-current": source_snapshot(current)}, [11], db)
        self.assertEqual(result["ref-current"]["revision_id"], str(UUID(int=1011)))
        self.assertEqual(db.locks, [False])

    async def test_current_revision_repository_is_used_instead_of_historical_rows(self):
        db = self.database([chunk()])

        class HistoricalRepository(db.repository):
            async def list_by_ids(self, ids):
                raise AssertionError("unfiltered historical lookup was used")

            async def list_current_by_ids(self, ids, *, lock_products=False):
                db.requested_ids.append(list(ids))
                db.locks.append(lock_products)
                return []

        db.repository = HistoricalRepository
        self.assertEqual(await self.refresh({"ref-old": source()}, [11], db), {})

    async def test_matching_chunk_cannot_be_reused_for_an_unrequested_product(self):
        db = self.database([chunk()])
        self.assertEqual(await self.refresh({"ref-old": source()}, [22], db), {})
        self.assertEqual(db.factory_calls, 0)

    async def test_empty_product_scope_never_opens_a_database_session(self):
        db = self.database([chunk()])
        self.assertEqual(await self.refresh({"ref-old": source()}, [], db), {})
        self.assertEqual(db.factory_calls, 0)

    async def test_legacy_and_forged_sources_are_discarded_before_database_access(self):
        db = self.database([chunk()])
        cache = {
            "ref-legacy": {"product_id": 11, "content": "无版本"},
            "ref-forged": dict(source(), content_hash="f" * 64),
        }
        self.assertEqual(await self.refresh(cache, [11], db), {})
        self.assertEqual(db.factory_calls, 0)

    async def test_revalidation_is_bounded_to_eight_explicit_products(self):
        cache = {f"ref-{number}": source(number, product_id=number) for number in range(1, 10)}
        db = self.database([chunk(number, product_id=number) for number in range(1, 10)])
        result = await self.refresh(cache, list(range(1, 10)), db)
        self.assertEqual(list(result), [f"ref-{number}" for number in range(1, 9)])
        self.assertEqual(db.requested_ids, [[str(UUID(int=number)) for number in range(1, 9)]])

    async def test_revalidation_is_bounded_to_forty_cached_sources(self):
        cache = {f"ref-{number}": source(number) for number in range(1, 46)}
        db = self.database([chunk(number) for number in range(1, 46)])
        result = await self.refresh(cache, [11], db)
        self.assertEqual(list(result), [f"ref-{number}" for number in range(6, 46)])
        self.assertEqual(db.requested_ids, [[str(UUID(int=number)) for number in range(6, 46)]])

    async def test_duplicate_references_to_one_chunk_use_one_reload(self):
        cached = source()
        db = self.database([chunk()])
        result = await self.refresh({"ref-first": cached, "ref-second": cached}, [11, 11], db)
        self.assertEqual(set(result), {"ref-first", "ref-second"})
        self.assertEqual(db.requested_ids, [[cached["chunk_id"]]])
        self.assertEqual(db.archive_calls, [chunk().source_sha256])
        result["ref-first"]["section_path"].append("单独修改")
        self.assertEqual(result["ref-second"]["section_path"], ["保险责任", "等待期"])

    async def test_refresh_does_not_mutate_cached_sources(self):
        cache = {"ref-original": source()}
        before = copy.deepcopy(cache)
        db = self.database([chunk()])
        result = await self.refresh(cache, [11], db)
        result["ref-original"]["section_path"].append("修改返回值")
        self.assertEqual(cache, before)

    async def test_database_errors_propagate_for_caller_fallback_and_close_the_session(self):
        cache = {"ref-original": source()}
        before = copy.deepcopy(cache)
        db = self.database(error=RuntimeError("offline database"))
        with self.assertRaisesRegex(RuntimeError, "offline database"):
            await self.refresh(cache, [11], db)
        self.assertEqual(cache, before)
        self.assertEqual(db.closed, 1)

    async def test_explicit_session_factory_overrides_the_default_factory(self):
        db = self.database([chunk()])
        with (patch.object(source_reuse, "AsyncSessionFactory", side_effect=AssertionError("default session used")),
              patch.object(source_reuse, "ParentChunkRepository", db.repository),
              patch.object(source_reuse, "archived_pdf_path", db.archived_pdf_path)):
            result = await source_reuse.refresh_reusable_sources({"ref-source": source()}, [11], session_factory=db.factory)
        self.assertEqual(set(result), {"ref-source"})
        self.assertEqual(db.factory_calls, 1)


class VerifyCurrentEvidenceSourcesTests(unittest.IsolatedAsyncioTestCase):
    database = RefreshReusableSourcesTests.database

    async def verify(self, sources, db, **kwargs):
        with (patch.object(source_reuse, "AsyncSessionFactory", db.factory),
              patch.object(source_reuse, "ParentChunkRepository", db.repository),
              patch.object(source_reuse, "archived_pdf_path", db.archived_pdf_path)):
            return await source_reuse.verify_current_evidence_sources(sources, **kwargs)

    async def test_legacy_sources_without_chunk_or_revision_ids_require_fresh_research(self):
        db = self.database()
        for legacy in ({"product_id": 11, "content": "Legacy source"},
                       {key: value for key, value in source().items() if key != "revision_id"},
                       {key: value for key, value in source().items() if key != "chunk_id"}):
            with self.subTest(legacy=legacy), self.assertRaisesRegex(ValueError, "重新研究"):
                await self.verify({"ref-legacy": legacy}, db)
        self.assertEqual(db.factory_calls, 0)

    async def test_valid_versioned_evidence_is_reloaded_without_mutating_sources(self):
        sources = {"ref-first": source(), "ref-second": source()}
        before = copy.deepcopy(sources)
        db = self.database([chunk()])
        self.assertIsNone(await self.verify(sources, db))
        self.assertEqual(db.requested_ids, [[sources["ref-first"]["chunk_id"]]])
        self.assertEqual(sources, before)
        self.assertEqual(db.closed, 1)

    async def test_missing_or_changed_database_evidence_blocks_confirmation(self):
        cases = {
            "deleted": [],
            "content": [chunk(content="Changed authoritative clause")],
            "clause": [chunk(clause_name="Corrected clause")],
            "section": [chunk(section_path=["Exclusions"])],
            "product": [chunk(product_id=22)],
            "identity": [chunk(2)],
            "revision": [chunk(revision_id=UUID(int=2022))],
            "pdf": [chunk(source_sha256='f' * 64)],
            "page": [chunk(page_number=2)],
        }
        for name, rows in cases.items():
            with self.subTest(name=name):
                db = self.database(rows)
                with self.assertRaises(ValueError):
                    await self.verify({"ref-original": source()}, db)
                self.assertEqual(db.closed, 1)

    async def test_missing_or_tampered_archive_blocks_confirmation(self):
        for data in (None, b'tampered archive'):
            with self.subTest(data=data):
                db = self.database([chunk()])
                if data is None:
                    db.archives.clear()
                else:
                    db.archives[next(iter(db.archives))] = data
                with self.assertRaises(ValueError):
                    await self.verify({'ref-original': source()}, db)

    async def test_recomputed_wrong_pdf_or_page_identity_blocks_confirmation(self):
        for changes in (dict(source_sha256='f' * 64), dict(page_number=2)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                await self.verify({'ref-original': source(**changes)}, self.database([chunk()]))

    async def test_malformed_or_forged_versioned_sources_fail_before_database_access(self):
        original = source()
        for invalid in (
            dict(original, chunk_id=None),
            dict(original, chunk_id="not-a-uuid"),
            dict(original, chunk_id=UUID(original["chunk_id"]).hex),
            dict(original, content_hash="0" * 64),
            dict(original, content="Mutated cached text"),
            dict(original, revision_id=None),
            dict(original, revision_id="not-a-uuid"),
            dict(original, revision_id=UUID(int=1011).hex),
            {key: value for key, value in original.items() if key != "content_hash"},
        ):
            with self.subTest(invalid=invalid):
                db = self.database([chunk()])
                with self.assertRaises(ValueError):
                    await self.verify({"ref-invalid": invalid}, db)
                self.assertEqual(db.factory_calls, 0)

    async def test_all_evidence_sources_are_checked_even_beyond_the_forty_source_cache_bound(self):
        sources = {f"ref-{number}": source(number) for number in range(1, 46)}
        rows = [chunk(number) for number in range(1, 46)]
        valid_db = self.database(rows)
        self.assertIsNone(await self.verify(sources, valid_db))
        self.assertEqual(valid_db.requested_ids, [[str(UUID(int=number)) for number in range(1, 46)]])
        rows[0] = chunk(1, content="Oldest source changed")
        stale_db = self.database(rows)
        with self.assertRaises(ValueError):
            await self.verify(sources, stale_db)
        self.assertEqual(len(stale_db.requested_ids[0]), 45)

    async def test_database_failure_propagates_and_closes_the_session(self):
        db = self.database(error=RuntimeError("confirmation database unavailable"))
        with self.assertRaisesRegex(RuntimeError, "confirmation database unavailable"):
            await self.verify({"ref-original": source()}, db)
        self.assertEqual(db.closed, 1)

    async def test_explicit_session_factory_is_used_for_verification(self):
        db = self.database([chunk()])
        with (patch.object(source_reuse, "AsyncSessionFactory", side_effect=AssertionError("default session used")),
              patch.object(source_reuse, "ParentChunkRepository", db.repository),
              patch.object(source_reuse, "archived_pdf_path", db.archived_pdf_path)):
            self.assertIsNone(await source_reuse.verify_current_evidence_sources(
                {"ref-original": source()}, session_factory=db.factory,
            ))
        self.assertEqual(db.factory_calls, 1)

    async def test_supplied_session_and_product_lock_stay_in_the_callers_transaction(self):
        db = self.database([chunk()])
        supplied_session = object()
        self.assertIsNone(await self.verify(
            {"ref-original": source()}, db, session=supplied_session, lock_products=True,
        ))
        self.assertEqual(db.factory_calls, 0)
        self.assertEqual(db.closed, 0)
        self.assertEqual(db.sessions, [supplied_session])
        self.assertEqual(db.locks, [True])

    async def test_supplied_session_failure_is_propagated_without_closing_the_transaction(self):
        db = self.database(error=RuntimeError("caller transaction failed"))
        supplied_session = object()
        with self.assertRaisesRegex(RuntimeError, "caller transaction failed"):
            await self.verify({"ref-original": source()}, db, session=supplied_session)
        self.assertEqual(db.sessions, [supplied_session])
        self.assertEqual(db.factory_calls, 0)
        self.assertEqual(db.closed, 0)

    async def test_default_session_can_lock_current_products_and_is_closed(self):
        db = self.database([chunk()])
        await self.verify({"ref-original": source()}, db, lock_products=True)
        self.assertEqual(db.locks, [True])
        self.assertEqual(db.closed, 1)


if __name__ == "__main__":
    unittest.main()
