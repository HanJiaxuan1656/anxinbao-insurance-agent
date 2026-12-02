"""Offline regressions: no real SDK, model, database or environment is used."""

import importlib.util
import sys
import types
import unittest
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch


ROOT = Path(__file__).resolve().parents[1]


def fake_module(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


@contextmanager
def load_source(name, relative_path, dependencies=None):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {name: module, **(dependencies or {})}):
        spec.loader.exec_module(module)
        yield module


def logging_dependency():
    logger = types.SimpleNamespace(
        info=Mock(), warning=Mock(), exception=Mock()
    )
    return fake_module("app.core.logging", get_logger=lambda _: logger)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_import_is_lazy_and_runtime_proxy_survives_lifecycle(self):
        opened, closed = [], []

        @asynccontextmanager
        async def open_store():
            store = object()
            opened.append(store)
            try:
                yield store
            finally:
                closed.append(store)

        class Retriever:
            def __init__(self, store):
                self.retrieve = AsyncMock(return_value=["parent"])

        dependencies = {
            "offline_rag.retriever": fake_module(
                "offline_rag.retriever", ParentChunkRetriever=Retriever
            ),
            "offline_rag.vector_store": fake_module(
                "offline_rag.vector_store", open_vector_store=open_store
            ),
        }
        with load_source("offline_rag", "app/rag/__init__.py", dependencies) as rag:
            self.assertEqual(opened, [])
            proxy = rag.retriever
            with self.assertRaisesRegex(RuntimeError, "init_rag"):
                await proxy.retrieve("question", 3, 1)
            # Python can set this attribute when importing the same-named module.
            rag.retriever = dependencies["offline_rag.retriever"]
            target = await rag.init_rag()
            self.assertIs(await rag.init_rag(), target)
            self.assertIs(rag.retriever, proxy)
            self.assertEqual(len(opened), 1)
            self.assertEqual(await proxy.retrieve("question", 3, 1), ["parent"])
            target.retrieve.assert_awaited_once_with("question", 3, 1)
            await rag.close_rag()
            await rag.close_rag()
            self.assertEqual(closed, opened)
            with self.assertRaisesRegex(RuntimeError, "init_rag"):
                await proxy.retrieve("question", 3, 1)

    async def test_retriever_initialization_failure_closes_store(self):
        closed = []

        @asynccontextmanager
        async def open_store():
            try:
                yield object()
            finally:
                closed.append(True)

        dependencies = {
            "offline_rag.retriever": fake_module(
                "offline_rag.retriever",
                ParentChunkRetriever=Mock(side_effect=ValueError("startup failed")),
            ),
            "offline_rag.vector_store": fake_module(
                "offline_rag.vector_store", open_vector_store=open_store
            ),
        }
        with load_source("offline_rag", "app/rag/__init__.py", dependencies) as rag:
            with self.assertRaisesRegex(ValueError, "startup failed"):
                await rag.init_rag()
            self.assertEqual(closed, [True])
            self.assertIsNone(rag._resources)
            self.assertIsNone(rag.retriever.target)


class VectorStoreTests(unittest.IsolatedAsyncioTestCase):
    def dependencies(self, *, fail_init=False, lazy_async=False, fail_close=False):
        self.events = []
        events = self.events

        class SyncClient:
            def close(self):
                events.append("sync_closed")

        class AsyncClient:
            async def close(self):
                events.append("async_closed")
                if fail_close:
                    raise RuntimeError("async close failed")

        class Store:
            def __init__(self, **kwargs):
                self.options = kwargs
                self._milvus_client = SyncClient()
                self._async_milvus_client = None if lazy_async else AsyncClient()
                if fail_init:
                    raise ValueError("SDK init failed")

        self.AsyncClient = AsyncClient
        return {
            "langchain_community.embeddings": fake_module(
                "langchain_community.embeddings", DashScopeEmbeddings=Mock()
            ),
            "langchain_milvus": fake_module(
                "langchain_milvus", Milvus=Store, BM25BuiltInFunction=Mock()
            ),
            "app.core.config": fake_module(
                "app.core.config",
                settings=types.SimpleNamespace(
                    rag=types.SimpleNamespace(
                        embedding_provider="dashscope",
                        embedding_model="fake", milvus_url="http://offline",
                        milvus_collection_name="offline_embedding_v2",
                    ),
                    dashscope=types.SimpleNamespace(api_key="offline-test"),
                ),
            ),
        }

    def test_embedding_factory_selects_configured_provider(self):
        ollama_embeddings = Mock()
        dashscope_embeddings = Mock()
        base = self.dependencies()
        base["langchain_community.embeddings"] = fake_module(
            "langchain_community.embeddings", DashScopeEmbeddings=dashscope_embeddings
        )
        base["langchain_ollama"] = fake_module(
            "langchain_ollama", OllamaEmbeddings=ollama_embeddings
        )
        rag_settings = types.SimpleNamespace(
            embedding_provider="dashscope",
            embedding_model="text-embedding-v3",
            milvus_url="http://offline",
        )
        base["app.core.config"] = fake_module(
            "app.core.config",
            settings=types.SimpleNamespace(
                rag=rag_settings,
                llm=types.SimpleNamespace(ollama_base_url="http://offline:11434"),
                dashscope=types.SimpleNamespace(api_key="offline-test"),
            ),
        )
        with load_source("offline_embedding", "app/rag/vector_store.py", base) as module:
            module.build_embeddings()
            dashscope_embeddings.assert_called_once_with(
                model="text-embedding-v3", dashscope_api_key="offline-test"
            )

            rag_settings.embedding_provider = "ollama"
            rag_settings.embedding_model = "qwen3-embedding:8b"
            module.build_embeddings()
            ollama_embeddings.assert_called_once_with(
                model="qwen3-embedding:8b", base_url="http://offline:11434"
            )

            rag_settings.embedding_provider = "unknown"
            with self.assertRaises(ValueError):
                module.build_embeddings()

    async def test_factory_uses_configured_collection_in_both_modes(self):
        for read_only in (False, True):
            with self.subTest(read_only=read_only):
                with load_source(
                    "offline_vector", "app/rag/vector_store.py", self.dependencies(),
                ) as module:
                    async with module.open_vector_store(read_only=read_only) as store:
                        self.assertEqual(
                            store.options["collection_name"], "offline_embedding_v2"
                        )

    async def test_embedding_clients_are_closed_on_exit(self):
        closed = []

        class SyncClient:
            def close(self):
                closed.append("embedding_sync")

        class AsyncClient:
            async def close(self):
                closed.append("embedding_async")

        embedding = types.SimpleNamespace(
            _client=SyncClient(), _async_client=AsyncClient(),
        )
        deps = self.dependencies()
        deps["langchain_community.embeddings"] = fake_module(
            "langchain_community.embeddings",
            DashScopeEmbeddings=Mock(return_value=embedding),
        )
        with load_source("offline_vector_embedding_close", "app/rag/vector_store.py", deps) as module:
            async with module.open_vector_store():
                pass
        self.assertIn("embedding_sync", closed)
        self.assertIn("embedding_async", closed)

    async def test_partial_sdk_initialization_closes_both_clients(self):
        with load_source(
            "offline_vector", "app/rag/vector_store.py",
            self.dependencies(fail_init=True),
        ) as module:
            with self.assertRaisesRegex(ValueError, "SDK init failed"):
                async with module.open_vector_store():
                    self.fail("failed construction must not enter the body")
        self.assertEqual(self.events, ["async_closed", "sync_closed"])

    async def test_async_close_failure_does_not_skip_sync_close(self):
        with load_source(
            "offline_vector", "app/rag/vector_store.py",
            self.dependencies(fail_close=True),
        ) as module:
            with self.assertRaisesRegex(RuntimeError, "async close failed"):
                async with module.open_vector_store():
                    pass
        self.assertEqual(self.events, ["async_closed", "sync_closed"])

    async def test_async_client_created_during_use_is_closed(self):
        with load_source(
            "offline_vector", "app/rag/vector_store.py",
            self.dependencies(lazy_async=True),
        ) as module:
            async with module.open_vector_store() as store:
                self.assertEqual(self.events, [])
                store._async_milvus_client = self.AsyncClient()
        self.assertEqual(self.events, ["async_closed", "sync_closed"])


class RetrieverTests(unittest.IsolatedAsyncioTestCase):
    async def test_collection_created_after_api_start_refreshes_schema(self):
        state = {"exists": False, "indexes_ready": False}
        parent = types.SimpleNamespace(id="parent-1", product_id=1)

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        repository = types.SimpleNamespace(
            list_active_parent_ids=AsyncMock(return_value=["parent-1"]),
            list_current_by_ids=AsyncMock(return_value=[parent]),
        )
        dependencies = {
            "langchain_milvus": fake_module("langchain_milvus", Milvus=object),
            "pymilvus": fake_module(
                "pymilvus", Function=Mock(),
                FunctionType=types.SimpleNamespace(RERANK="rerank"),
            ),
            "app.core.config": fake_module(
                "app.core.config", settings=types.SimpleNamespace(
                    rag=types.SimpleNamespace(reranker_model="fake")
                ),
            ),
            "app.infra.database": fake_module(
                "app.infra.database", AsyncSessionFactory=Session
            ),
            "app.rag.models": fake_module("app.rag.models", ParentChunk=object),
            "app.rag.repository": fake_module(
                "app.rag.repository", ParentChunkRepository=lambda _: repository
            ),
            "app.core.logging": logging_dependency(),
        }

        class Store:
            fields = []
            search_params = None
            _vector_field = ["dense", "sparse"]
            collection_name = "insurance_collection"
            client = types.SimpleNamespace(
                has_collection=lambda _: state["exists"]
            )

            def _extract_fields(self):
                self.fields = ["text", "dense", "sparse", "parent_id", "product_id"]

            def _create_search_params(self):
                self.search_params = [{}, {}] if state["indexes_ready"] else [{}]

        store = Store()
        store.asimilarity_search = AsyncMock(return_value=[
            types.SimpleNamespace(metadata={"parent_id": "parent-1"}),
            types.SimpleNamespace(metadata={"parent_id": "parent-1"}),
        ])
        with load_source(
            "offline_retriever", "app/rag/retriever.py", dependencies
        ) as module:
            retriever = module.ParentChunkRetriever(store)
            self.assertEqual(await retriever.retrieve("question", 3, 1), [])
            state["exists"] = True
            self.assertEqual(await retriever.retrieve("question", 3, 1), [])
            store.asimilarity_search.assert_not_awaited()
            state["indexes_ready"] = True
            self.assertEqual(await retriever.retrieve("question", 3, 1), [parent])
            repository.list_current_by_ids.assert_awaited_once_with(["parent-1"])
            self.assertEqual(len(store.search_params), 2)
            self.assertEqual(store.asimilarity_search.await_args.kwargs["fetch_k"], 10)

    async def test_missing_parent_chunk_is_skipped_and_schema_refresh_is_serialized(self):
        import asyncio

        parent = types.SimpleNamespace(id="parent-1", product_id=1)
        repository = types.SimpleNamespace(
            list_active_parent_ids=AsyncMock(return_value=["parent-1", "parent-missing"]),
            list_current_by_ids=AsyncMock(return_value=[parent]),
        )

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        dependencies = {
            "langchain_milvus": fake_module("langchain_milvus", Milvus=object),
            "pymilvus": fake_module(
                "pymilvus",
                Function=lambda **kwargs: types.SimpleNamespace(**kwargs),
                FunctionType=types.SimpleNamespace(RERANK="rerank"),
            ),
            "app.core.config": fake_module(
                "app.core.config", settings=types.SimpleNamespace(
                    rag=types.SimpleNamespace(reranker_model="fake")
                ),
            ),
            "app.infra.database": fake_module(
                "app.infra.database", AsyncSessionFactory=Session
            ),
            "app.rag.models": fake_module("app.rag.models", ParentChunk=object),
            "app.rag.repository": fake_module(
                "app.rag.repository", ParentChunkRepository=lambda _: repository
            ),
            "app.core.logging": logging_dependency(),
        }

        extract_calls = 0

        class Store:
            fields = []
            search_params = None
            _vector_field = ["dense", "sparse"]
            collection_name = "insurance_collection"
            client = types.SimpleNamespace(has_collection=lambda _: True)

            def _extract_fields(self):
                nonlocal extract_calls
                extract_calls += 1
                self.fields = ["text", "dense", "sparse", "parent_id", "product_id"]

            def _create_search_params(self):
                self.search_params = [{}, {}]

        store = Store()
        store.asimilarity_search = AsyncMock(return_value=[
            types.SimpleNamespace(metadata={"parent_id": "parent-missing"}),
            types.SimpleNamespace(metadata={"parent_id": "parent-1"}),
        ])
        with load_source(
            "offline_retriever_safe", "app/rag/retriever.py", dependencies
        ) as module:
            retriever = module.ParentChunkRetriever(store)
            first, second = await asyncio.gather(
                retriever.retrieve("q1", 3, 1),
                retriever.retrieve("q2", 3, 1),
            )
            self.assertEqual(extract_calls, 1)
            self.assertEqual(first, [parent])
            self.assertEqual(second, [parent])


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def original_document():
        from hashlib import sha256
        page = types.SimpleNamespace(number=1, text="body", text_sha256=sha256(b"body").hexdigest())
        return types.SimpleNamespace(source_sha256="a" * 64, pages=(page,),
                                     extractor_version="pypdf:7.0.1")

    def dependencies(self, engine, open_store):
        return {
            "langchain_core.documents": fake_module(
                "langchain_core.documents", Document=lambda **kwargs: types.SimpleNamespace(**kwargs)
            ),
            "langchain_milvus": fake_module("langchain_milvus", Milvus=object),
            "langchain_text_splitters": fake_module(
                "langchain_text_splitters", RecursiveCharacterTextSplitter=Mock(),
            ),
            "sqlalchemy": fake_module("sqlalchemy", text=lambda value: value),
            "app.core.config": fake_module(
                "app.core.config", APP_ROOT=ROOT, settings=types.SimpleNamespace()
            ),
            "app.infra.database": fake_module(
                "app.infra.database", AsyncSessionFactory=Mock(), engine=engine
            ),
            "app.modules.product.models": fake_module(
                "app.modules.product.models", Product=object
            ),
            "app.rag.models": fake_module("app.rag.models", ParentChunk=object, ClauseRevision=lambda **kwargs: types.SimpleNamespace(**kwargs)),
            "app.rag.repository": fake_module(
                "app.rag.repository", ParentChunkRepository=Mock()
            ),
            "app.rag.vector_store": fake_module(
                "app.rag.vector_store", open_vector_store=open_store
            ),
            "app.rag.pdf_provenance": fake_module(
                "app.rag.pdf_provenance", extract_pdf_pages=Mock(), PdfDocument=object,
                ORIGINAL_PROVENANCE_VERSION="pdf_text_v1",
                archived_pdf_path=Mock(),
            ),
            "app.core.logging": logging_dependency(),
        }

    async def test_store_acquisition_and_cleanup_are_inside_ingestion_lock(self):
        events = []
        store = object()

        class Connection:
            async def execute(self, query, parameters):
                events.append("lock_acquired")

        class Engine:
            @asynccontextmanager
            async def begin(self):
                try:
                    yield Connection()
                finally:
                    events.append("lock_released")

        @asynccontextmanager
        async def open_store():
            self.assertEqual(events[-1], "lock_acquired")
            events.append("store_opened")
            try:
                yield store
            finally:
                events.append("store_closed")

        async def save_parents(_, *, revision):
            events.append("parents_committed")

        def save_children(product_id, children, actual_store):
            self.assertIs(actual_store, store)
            events.append("children_saved")

        with load_source(
            "offline_pipeline", "app/rag/pipeline.py",
            self.dependencies(Engine(), open_store),
        ) as module:
            pipeline = module.RAGPipeline()
            pipeline._source_hash = Mock(return_value="a" * 64)
            pipeline._read_source_pages = Mock(return_value=self.original_document())
            pipeline._chunk = Mock(return_value=(["parent"], ["child"]))
            pipeline._save_parent_chunks = save_parents
            pipeline._save_child_chunks = save_children
            pipeline._publish_revision = AsyncMock(side_effect=lambda *_: events.append("revision_published"))
            pipeline._cleanup_old_vectors = Mock(side_effect=lambda *_: events.append("old_vectors_cleaned"))
            await pipeline.ingest(types.SimpleNamespace(id=1, clause_name="a.pdf"))
        self.assertEqual(events, [
            "lock_acquired", "store_opened", "parents_committed",
            "children_saved", "revision_published", "old_vectors_cleaned", "store_closed", "lock_released",
        ])

    async def test_parse_failure_never_opens_a_database_or_vector_store(self):
        engine = types.SimpleNamespace(begin=Mock())
        open_store = Mock()
        with load_source(
            "offline_pipeline", "app/rag/pipeline.py",
            self.dependencies(engine, open_store),
        ) as module:
            pipeline = module.RAGPipeline()
            pipeline._source_hash = Mock(return_value="a" * 64)
            pipeline._read_source_pages = Mock(side_effect=ValueError("parse failed"))
            with self.assertRaisesRegex(ValueError, "parse failed"):
                await pipeline.ingest(types.SimpleNamespace(id=1, clause_name="a.pdf"))
        engine.begin.assert_not_called()
        open_store.assert_not_called()

    async def test_incomplete_new_batch_only_compensates_new_parent_ids(self):
        children = [
            types.SimpleNamespace(metadata={"parent_id": "new-1"}),
            types.SimpleNamespace(metadata={"parent_id": "new-2"}),
        ]
        store = types.SimpleNamespace(
            collection_name="insurance_collection",
            add_documents=Mock(return_value=["only-one"]),
            delete=Mock(return_value=True),
            client=types.SimpleNamespace(has_collection=Mock(return_value=True)),
        )
        with load_source(
            "offline_pipeline", "app/rag/pipeline.py",
            self.dependencies(object(), Mock()),
        ) as module:
            with self.assertRaisesRegex(RuntimeError, "返回数量不完整"):
                module.RAGPipeline()._save_child_chunks(1, children, store)
        store.delete.assert_called_once()
        expression = store.delete.call_args.kwargs["expr"]
        self.assertIn('parent_id in ["new-1", "new-2"]', expression)
        self.assertNotIn("not in", expression)

    async def test_old_delete_failure_keeps_complete_new_vectors(self):
        children = [types.SimpleNamespace(metadata={"parent_id": "new-1"})]
        store = types.SimpleNamespace(
            collection_name="insurance_collection",
            add_documents=Mock(return_value=["id-1"]),
            delete=Mock(return_value=False),
            client=types.SimpleNamespace(query=Mock(return_value=[{"count(*)": 1}])),
        )
        with load_source(
            "offline_pipeline", "app/rag/pipeline.py",
            self.dependencies(object(), Mock()),
        ) as module:
            pipeline = module.RAGPipeline()
            pipeline._save_child_chunks(1, children, store)
            store.delete.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "向量删除失败"):
                pipeline._cleanup_old_vectors(1, children, store)
        store.delete.assert_called_once()
        self.assertIn("parent_id not in", store.delete.call_args.kwargs["expr"])
        self.assertEqual(
            store.client.query.call_args.kwargs["consistency_level"], "Strong"
        )


if __name__ == "__main__":
    unittest.main()
