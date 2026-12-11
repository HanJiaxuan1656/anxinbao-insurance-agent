"""Offline regressions: no real SDK, model, database or environment is used."""

import importlib.util
import sys
import tempfile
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
                        embedding_model="fake", milvus_url="http://offline"
                    ),
                    dashscope=types.SimpleNamespace(api_key="offline-test"),
                ),
            ),
        }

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
        parent = types.SimpleNamespace(id="parent-1")

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        repository = types.SimpleNamespace(
            list_by_ids=AsyncMock(return_value=[parent])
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
            repository.list_by_ids.assert_awaited_once_with(["parent-1"])
            self.assertEqual(len(store.search_params), 2)
            self.assertEqual(store.asimilarity_search.await_args.kwargs["fetch_k"], 10)

    async def test_missing_parent_chunk_is_skipped_and_schema_refresh_is_serialized(self):
        import asyncio

        parent = types.SimpleNamespace(id="parent-1")
        repository = types.SimpleNamespace(list_by_ids=AsyncMock(return_value=[parent]))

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
    def dependencies(self, engine, open_store):
        return {
            "app.core.llm": fake_module(
                "app.core.llm", build_chat_model=Mock(),
                finish_reason_of=Mock(return_value="stop"),
                register_client_cleanup=Mock()
            ),
            "langchain_core.documents": fake_module(
                "langchain_core.documents", Document=object
            ),
            "langchain_milvus": fake_module("langchain_milvus", Milvus=object),
            "langchain_text_splitters": fake_module(
                "langchain_text_splitters", MarkdownHeaderTextSplitter=Mock(),
                RecursiveCharacterTextSplitter=Mock(),
            ),
            "mineru": fake_module("mineru", MinerU=Mock()),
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
            "app.rag.models": fake_module("app.rag.models", ParentChunk=object),
            "app.rag.repository": fake_module(
                "app.rag.repository", ParentChunkRepository=Mock()
            ),
            "app.rag.vector_store": fake_module(
                "app.rag.vector_store", open_vector_store=open_store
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

        async def save_parents(_):
            events.append("parents_committed")

        def save_children(product_id, children, actual_store):
            self.assertIs(actual_store, store)
            events.append("children_saved")

        with load_source(
            "offline_pipeline", "app/rag/pipeline.py",
            self.dependencies(Engine(), open_store),
        ) as module:
            pipeline = module.RAGPipeline()
            pipeline._parse_and_optimize = Mock(return_value="body")
            pipeline._chunk = Mock(return_value=(["parent"], ["child"]))
            pipeline._save_parent_chunks = save_parents
            pipeline._save_child_chunks = save_children
            await pipeline.ingest(types.SimpleNamespace(id=1, clause_name="a.pdf"))
        self.assertEqual(events, [
            "lock_acquired", "store_opened", "parents_committed",
            "children_saved", "store_closed", "lock_released",
        ])

    async def test_parse_failure_never_opens_a_database_or_vector_store(self):
        engine = types.SimpleNamespace(begin=Mock())
        open_store = Mock()
        with load_source(
            "offline_pipeline", "app/rag/pipeline.py",
            self.dependencies(engine, open_store),
        ) as module:
            pipeline = module.RAGPipeline()
            pipeline._parse_and_optimize = Mock(side_effect=ValueError("parse failed"))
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
            with self.assertRaisesRegex(RuntimeError, "向量删除失败"):
                module.RAGPipeline()._save_child_chunks(1, children, store)
        store.delete.assert_called_once()
        self.assertIn("parent_id not in", store.delete.call_args.kwargs["expr"])
        self.assertEqual(
            store.client.query.call_args.kwargs["consistency_level"], "Strong"
        )

    async def test_markdown_clause_skips_mineru_and_optimization_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "raw" / "kb"
            clause_dir.mkdir(parents=True)
            body = (
                "# 演示条款\n\n## 第一章 等待期\n\n"
                "### 第一条 等待期\n等待期为 90 天。\n"
            )
            (clause_dir / "演示条款.md").write_text(body, encoding="utf-8")

            deps = self.dependencies(object(), Mock())
            deps["app.core.config"] = fake_module(
                "app.core.config",
                APP_ROOT=root,
                settings=types.SimpleNamespace(
                    rag=types.SimpleNamespace(optimization_max_tokens=1024)
                ),
            )
            with load_source(
                "offline_pipeline", "app/rag/pipeline.py", deps
            ) as module:
                pipeline = module.RAGPipeline()
                pipeline._cache_dir = root / "cache"
                pipeline._mineru = Mock()
                pipeline._model = Mock()
                result = pipeline._parse_and_optimize("演示条款.md")

            self.assertEqual(result, body.strip())
            pipeline._mineru.extract.assert_not_called()
            pipeline._model.invoke.assert_not_called()
            optimized = root / "cache" / "optimized" / "演示条款.md"
            self.assertEqual(optimized.read_text(encoding="utf-8"), body.strip())
            self.assertFalse((root / "cache" / "parsed").exists())

    async def test_pdf_clause_still_runs_optimization_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "raw" / "kb"
            clause_dir.mkdir(parents=True)
            (clause_dir / "a.pdf").write_bytes(b"dummy pdf")

            deps = self.dependencies(object(), Mock())
            deps["app.core.config"] = fake_module(
                "app.core.config",
                APP_ROOT=root,
                settings=types.SimpleNamespace(
                    rag=types.SimpleNamespace(
                        optimization_max_tokens=1024, parse_timeout=900
                    )
                ),
            )
            with load_source(
                "offline_pipeline", "app/rag/pipeline.py", deps
            ) as module:
                pipeline = module.RAGPipeline()
                pipeline._cache_dir = root / "cache"
                pipeline._extract_markdown = Mock(return_value="# 原始\n正文")
                pipeline._model = Mock()
                pipeline._model.invoke.return_value = types.SimpleNamespace(
                    content="  # 优化后\n正文  ", usage_metadata={"total_tokens": 10}
                )
                result = pipeline._parse_and_optimize("a.pdf")

            self.assertEqual(result, "# 优化后\n正文")
            pipeline._model.invoke.assert_called_once()
            optimized = root / "cache" / "optimized" / "a.md"
            self.assertEqual(
                optimized.read_text(encoding="utf-8"), "# 优化后\n正文"
            )

    async def test_markdown_clause_validates_content_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "raw" / "kb"
            clause_dir.mkdir(parents=True)
            (clause_dir / "空条款.md").write_text("   \n", encoding="utf-8")

            deps = self.dependencies(object(), Mock())
            deps["app.core.config"] = fake_module(
                "app.core.config",
                APP_ROOT=root,
                settings=types.SimpleNamespace(),
            )
            with load_source(
                "offline_pipeline", "app/rag/pipeline.py", deps
            ) as module:
                pipeline = module.RAGPipeline()
                pipeline._cache_dir = root / "cache"
                pipeline._mineru = Mock()
                pipeline._model = Mock()

                with self.assertRaisesRegex(ValueError, "内容为空"):
                    pipeline._parse_and_optimize("空条款.md")
                with self.assertRaisesRegex(ValueError, "条款文件必须位于"):
                    pipeline._parse_and_optimize("../越界条款.md")
                with self.assertRaises(FileNotFoundError):
                    pipeline._parse_and_optimize("不存在条款.md")

            pipeline._mineru.extract.assert_not_called()
            pipeline._model.invoke.assert_not_called()


if __name__ == "__main__":
    unittest.main()
