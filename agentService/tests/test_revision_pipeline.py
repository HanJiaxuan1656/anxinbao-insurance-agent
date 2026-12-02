"""Publication boundaries, without contacting PDF/model/vector services."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
import asyncio
from hashlib import sha256
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import test_rag_lifecycle as lifecycle
from test_rag_lifecycle import load_source


class RevisionPipelineTests(unittest.IsolatedAsyncioTestCase):
    def setup_pipeline(self, *, vector_error=None, publish_error=None, cleanup_error=None):
        events = []
        state = SimpleNamespace(active="old", revision=None, events=events)

        class Connection:
            async def execute(self, *_):
                events.append("locked")

        class Engine:
            @asynccontextmanager
            async def begin(self):
                yield Connection()

        @asynccontextmanager
        async def store_scope():
            yield object()

        dependencies = lifecycle.PipelineTests().dependencies(Engine(), store_scope)
        dependencies["app.rag.models"].ClauseRevision = lambda **kwargs: SimpleNamespace(**kwargs)
        dependencies["app.rag.models"].ParentChunk = lambda **kwargs: SimpleNamespace(**kwargs)
        return dependencies, state

    async def run_ingest(self, *, vector_error=None, publish_error=None, cleanup_error=None, replace_during_vectors=False, commit_unknown=False, archive_error=None):
        dependencies, state = self.setup_pipeline()
        dependencies["app.rag.pdf_provenance"].archived_pdf_path.side_effect = archive_error
        with load_source("revision_pipeline", "app/rag/pipeline.py", dependencies) as module:
            pipeline = module.RAGPipeline()
            pipeline._source_hash = Mock(return_value="a" * 64)
            pipeline._read_source_pages = Mock(return_value=lifecycle.PipelineTests.original_document())
            pipeline._chunk = Mock(return_value=([SimpleNamespace(id="new-parent")], ["new-child"]))

            async def prepare(parents, *, revision=None):
                state.revision = revision
                state.events.append("prepared")
                self.assertEqual(state.active, "old")

            def vectors(*_):
                state.events.append("vectors_verified")
                self.assertEqual(state.active, "old")
                if vector_error:
                    raise vector_error
                if replace_during_vectors:
                    pipeline._source_hash.return_value = "b" * 64

            async def publish(product, revision_id):
                state.events.append("published")
                self.assertEqual(revision_id, state.revision.id)
                if commit_unknown:
                    state.active = str(revision_id)
                    raise RuntimeError("commit acknowledgement lost")
                if publish_error:
                    raise publish_error
                state.active = str(revision_id)

            def cleanup(*_):
                self.assertEqual(state.active, str(state.revision.id))
                state.events.append("old_vectors_cleaned")
                if cleanup_error:
                    raise cleanup_error

            pipeline._save_parent_chunks = prepare
            pipeline._save_child_chunks = vectors
            pipeline._publish_revision = publish
            pipeline._cleanup_old_vectors = cleanup
            try:
                await pipeline.ingest(SimpleNamespace(id=1, clause_name="a.pdf"))
            except BaseException as error:
                state.error = error
            state.chunk_call = pipeline._chunk.call_args
        return state

    async def test_complete_vectors_are_verified_before_the_active_pointer_changes(self):
        state = await self.run_ingest()
        self.assertFalse(hasattr(state, "error"), getattr(state, "error", None))
        self.assertEqual(state.events, ["locked", "prepared", "vectors_verified", "published", "old_vectors_cleaned"])
        self.assertEqual(state.active, str(state.revision.id))
        self.assertEqual(state.revision.source_sha256, "a" * 64)
        self.assertEqual(state.chunk_call.kwargs["revision_id"], state.revision.id)

    async def test_vector_failure_preserves_the_active_revision_and_never_cleans_old_vectors(self):
        state = await self.run_ingest(vector_error=RuntimeError("incomplete vectors"))
        self.assertIsInstance(getattr(state, "error", None), RuntimeError)
        self.assertEqual(state.active, "old")
        self.assertEqual(state.events, ["locked", "prepared", "vectors_verified"])

    async def test_failed_publication_preserves_old_revision_and_keeps_all_vectors(self):
        state = await self.run_ingest(publish_error=RuntimeError("publish failed"))
        self.assertIsInstance(getattr(state, "error", None), RuntimeError)
        self.assertEqual(state.active, "old")
        self.assertEqual(state.events, ["locked", "prepared", "vectors_verified", "published"])

    async def test_cleanup_failure_after_commit_does_not_report_publication_as_failed(self):
        state = await self.run_ingest(cleanup_error=RuntimeError("cleanup unavailable"))
        self.assertFalse(hasattr(state, "error"), getattr(state, "error", None))
        self.assertEqual(state.active, str(state.revision.id))

    async def test_file_replaced_during_embedding_is_not_published(self):
        state = await self.run_ingest(replace_during_vectors=True)
        self.assertIsInstance(getattr(state, "error", None), ValueError)
        self.assertEqual(state.active, "old")
        self.assertNotIn("published", state.events)

    async def test_archive_lost_or_changed_during_embedding_keeps_the_old_active_revision(self):
        for error in (FileNotFoundError("archive missing"), ValueError("archive hash changed")):
            with self.subTest(error=type(error).__name__):
                state = await self.run_ingest(archive_error=error)
                self.assertIsInstance(getattr(state, "error", None), type(error))
                self.assertEqual(state.active, "old")
                self.assertNotIn("published", state.events)
                self.assertNotIn("old_vectors_cleaned", state.events)

    async def test_cancelled_vector_write_never_publishes_or_deletes_old_vectors(self):
        state = await self.run_ingest(vector_error=asyncio.CancelledError())
        self.assertIsInstance(getattr(state, "error", None), asyncio.CancelledError)
        self.assertEqual(state.active, "old")
        self.assertNotIn("published", state.events)
        self.assertNotIn("old_vectors_cleaned", state.events)

    async def test_unknown_commit_outcome_never_compensates_active_vectors(self):
        state = await self.run_ingest(commit_unknown=True)
        self.assertIsInstance(getattr(state, "error", None), RuntimeError)
        self.assertEqual(state.active, str(state.revision.id))
        self.assertNotIn("old_vectors_cleaned", state.events)

    async def test_matching_total_cannot_hide_missing_vectors_for_one_parent(self):
        dependencies, _ = self.setup_pipeline()
        children = [SimpleNamespace(metadata={"parent_id": value}) for value in ("new-1", "new-2")]
        store = SimpleNamespace(collection_name="insurance_collection",
                                add_documents=Mock(return_value=["id-1", "id-2"]),
                                client=SimpleNamespace(has_collection=Mock(return_value=True)),
                                delete=Mock(return_value=True))
        with load_source("revision_pipeline", "app/rag/pipeline.py", dependencies) as module:
            pipeline = module.RAGPipeline()
            pipeline._count_vectors = lambda expr, _: 2
            with self.assertRaisesRegex(RuntimeError, "父块.*数量"):
                pipeline._save_child_chunks(1, children, store)
        self.assertIn('parent_id in ["new-1", "new-2"]', store.delete.call_args.kwargs["expr"])

    async def test_file_change_during_parsing_stops_before_database_writes(self):
        dependencies, _ = self.setup_pipeline()
        with load_source("revision_pipeline", "app/rag/pipeline.py", dependencies) as module:
            pipeline = module.RAGPipeline()
            pipeline._source_hash = Mock(side_effect=["a" * 64, "b" * 64])
            pipeline._read_source_pages = Mock(return_value=lifecycle.PipelineTests.original_document())
            pipeline._chunk = Mock(return_value=(["parent"], ["child"]))
            pipeline._save_parent_chunks = AsyncMock()
            pipeline._save_child_chunks = Mock()
            with self.assertRaisesRegex(ValueError, "文件.*变更"):
                await pipeline.ingest(SimpleNamespace(id=1, clause_name="a.pdf"))
            pipeline._save_parent_chunks.assert_not_awaited()

    async def test_every_new_parent_is_bound_to_one_complete_revision(self):
        dependencies, _ = self.setup_pipeline()
        with load_source("revision_pipeline", "app/rag/pipeline.py", dependencies) as module:
            pipeline = module.RAGPipeline()
            pipeline._child_splitter = SimpleNamespace(split_documents=lambda sections: sections)
            revision_id = uuid4()
            original = lifecycle.PipelineTests.original_document()
            parents, children = pipeline._chunk(original, SimpleNamespace(id=1, clause_name="a.pdf"), revision_id=revision_id)
        self.assertEqual({parent.revision_id for parent in parents}, {revision_id})
        self.assertEqual({child.metadata["parent_id"] for child in children}, {str(parent.id) for parent in parents})
        self.assertEqual(parents[0].content, original.pages[0].text)
        self.assertEqual(parents[0].source_sha256, original.source_sha256)
        self.assertEqual(parents[0].page_number, 1)
        self.assertEqual(parents[0].page_text_sha256, original.pages[0].text_sha256)
        self.assertEqual(parents[0].provenance_version, "pdf_text_v1")
        self.assertEqual(parents[0].extractor_version, original.extractor_version)

    async def test_original_pages_preserve_whitespace_sup_and_physical_number(self):
        dependencies, _ = self.setup_pipeline()
        texts = ["  等待期９０天<sup>1</sup>\n第53页，共79页  ", "不保证续保。\n"]
        original = lifecycle.PipelineTests.original_document()
        original.pages = tuple(SimpleNamespace(number=i, text=text, text_sha256=sha256(text.encode()).hexdigest())
                               for i, text in enumerate(texts, 1))
        with load_source("revision_pipeline", "app/rag/pipeline.py", dependencies) as module:
            pipeline = module.RAGPipeline()
            pipeline._child_splitter = SimpleNamespace(split_documents=lambda documents: documents)
            parents, children = pipeline._chunk(original, SimpleNamespace(id=1, clause_name="a.pdf"), revision_id=uuid4())
        self.assertEqual([parent.content for parent in parents], texts)
        self.assertEqual([parent.page_number for parent in parents], [1, 2])
        self.assertEqual([child.page_content for child in children], texts)
        self.assertEqual([child.metadata["parent_id"] for child in children], [str(parent.id) for parent in parents])

    async def test_ingestion_does_not_use_model_rewritten_text_as_evidence(self):
        state = await self.run_ingest()
        self.assertFalse(hasattr(state, "error"), getattr(state, "error", None))
        original = state.chunk_call.args[0]
        self.assertEqual(original.pages[0].text, "body")
        self.assertEqual(state.revision.provenance_version, "pdf_text_v1")
        self.assertEqual(state.revision.page_count, 1)


if __name__ == "__main__":
    unittest.main()
