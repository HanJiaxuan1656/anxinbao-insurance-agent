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
        parent = types.SimpleNamespace(id="parent-1", product_id=1)

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        repository = types.SimpleNamespace(
            published_ids=AsyncMock(return_value=["parent-1"]), list_by_ids=AsyncMock(return_value=[parent])
        )
        dependencies = {
            "langchain_milvus": fake_module("langchain_milvus", Milvus=object),
            "pymilvus": fake_module(
                "pymilvus", Function=Mock(),
                FunctionType=types.SimpleNamespace(RERANK="rerank"),
            ),
            "app.core.config": fake_module(
                "app.core.config", settings=types.SimpleNamespace(
                    rag=types.SimpleNamespace(reranker_model="fake", enable_rerank=True)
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

        def make_client():
            return types.SimpleNamespace(
                has_collection=lambda _: state["exists"],
                list_indexes=lambda _, field_name="": (
                    ["idx"]
                    if (state["indexes_ready"] or field_name == "dense")
                    else []
                ),
            )

        class Store:
            vector_fields = ["dense", "sparse"]
            collection_name = "insurance_collection"

            def __init__(self, ready: bool) -> None:
                self.fields = ["text", "dense", "sparse", "parent_id", "product_id"] if ready else []
                self.search_params = [{}, {}] if ready else None
                self.client = make_client()
                self.asimilarity_search_with_score = AsyncMock(return_value=[
                    (types.SimpleNamespace(metadata={"parent_id": "parent-1"}), 0.9),
                    (types.SimpleNamespace(metadata={"parent_id": "parent-1"}), 0.8),
                ])

            def _extract_fields(self):
                raise AssertionError("不得调用私有 _extract_fields API")

            def _create_search_params(self):
                raise AssertionError("不得调用私有 _create_search_params API")

        initial_store = Store(ready=False)
        refreshed_store = Store(ready=True)
        factory = AsyncMock(return_value=refreshed_store)

        with load_source(
            "offline_retriever", "app/rag/retriever.py", dependencies
        ) as module:
            retriever = module.ParentChunkRetriever(initial_store, store_factory=factory)
            self.assertEqual(await retriever.retrieve("question", 3, 1), [])
            state["exists"] = True
            self.assertEqual(await retriever.retrieve("question", 3, 1), [])
            factory.assert_not_awaited()
            refreshed_store.asimilarity_search_with_score.assert_not_awaited()
            state["indexes_ready"] = True
            self.assertEqual(await retriever.retrieve("question", 3, 1), [parent])
            factory.assert_awaited_once()
            repository.list_by_ids.assert_awaited_once_with(["parent-1"])
            self.assertIn('parent_id in ["parent-1"]', refreshed_store.asimilarity_search_with_score.await_args.kwargs["expr"])
            self.assertEqual(len(retriever.vector_store.search_params), 2)
            self.assertEqual(
                refreshed_store.asimilarity_search_with_score.await_args.kwargs["fetch_k"], 10
            )

    async def test_missing_parent_chunk_is_skipped_and_schema_refresh_is_serialized(self):
        import asyncio

        parent = types.SimpleNamespace(id="parent-1", product_id=1)
        repository = types.SimpleNamespace(published_ids=AsyncMock(return_value=["parent-1"]), list_by_ids=AsyncMock(return_value=[parent]))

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
                    rag=types.SimpleNamespace(reranker_model="fake", enable_rerank=True)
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

        rebuild_calls = 0

        class Store:
            vector_fields = ["dense", "sparse"]
            collection_name = "insurance_collection"
            client = types.SimpleNamespace(
                has_collection=lambda _: True,
                list_indexes=lambda _, field_name="": ["idx"],
            )

            def __init__(self, ready: bool) -> None:
                self.fields = ["text", "dense", "sparse", "parent_id", "product_id"] if ready else []
                self.search_params = [{}, {}] if ready else None
                self.asimilarity_search_with_score = AsyncMock(return_value=[
                    (types.SimpleNamespace(metadata={"parent_id": "parent-missing"}), 0.95),
                    (types.SimpleNamespace(metadata={"parent_id": "parent-1"}), 0.80),
                ])

        initial_store = Store(ready=False)
        ready_store = Store(ready=True)

        async def store_factory():
            nonlocal rebuild_calls
            rebuild_calls += 1
            return ready_store

        with load_source(
            "offline_retriever_safe", "app/rag/retriever.py", dependencies
        ) as module:
            retriever = module.ParentChunkRetriever(
                initial_store, store_factory=store_factory
            )
            first, second = await asyncio.gather(
                retriever.retrieve("q1", 3, 1),
                retriever.retrieve("q2", 3, 1),
            )
            self.assertEqual(rebuild_calls, 1)
            self.assertEqual(first, [parent])
            self.assertEqual(second, [parent])

    async def test_unpublished_product_skips_milvus_and_large_manifest_batches_queries(self):
        published_batch = [f"p-{idx}" for idx in range(105)]
        state = {"ids": []}
        parents = [types.SimpleNamespace(id="p-0", product_id=1), types.SimpleNamespace(id="p-100", product_id=1)]

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        repository = types.SimpleNamespace(
            published_ids=AsyncMock(side_effect=lambda _: state["ids"]),
            list_by_ids=AsyncMock(return_value=parents),
        )
        dependencies = {
            "langchain_milvus": fake_module("langchain_milvus", Milvus=object),
            "pymilvus": fake_module(
                "pymilvus",
                Function=lambda **kwargs: types.SimpleNamespace(**kwargs),
                FunctionType=types.SimpleNamespace(RERANK="rerank"),
            ),
            "app.core.config": fake_module(
                "app.core.config", settings=types.SimpleNamespace(
                    rag=types.SimpleNamespace(reranker_model="fake", enable_rerank=True)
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

        calls = []

        class Store:
            vector_fields = ["dense", "sparse"]
            collection_name = "insurance_collection"
            fields = ["text", "dense", "sparse", "parent_id", "product_id"]
            search_params = [{}, {}]

            async def asimilarity_search_with_score(self, **kwargs):
                calls.append(kwargs)
                if "p-0" in kwargs["expr"]:
                    return [(types.SimpleNamespace(metadata={"parent_id": "p-0"}), 0.40)]
                return [(types.SimpleNamespace(metadata={"parent_id": "p-100"}), 0.95)]

        with load_source(
            "offline_retriever_batch", "app/rag/retriever.py", dependencies
        ) as module:
            retriever = module.ParentChunkRetriever(Store())
            self.assertEqual(await retriever.retrieve("question", 5, 1), [])
            self.assertEqual(len(calls), 0)

            state["ids"] = published_batch
            found = await retriever.retrieve("question", 5, 1)

            dependencies["app.core.config"].settings.rag.enable_rerank = False
            await retriever.retrieve("question", 5, 1)

        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[0]["fetch_k"], 15)
        self.assertEqual(calls[0]["reranker"].params["reranker"], "model")
        self.assertEqual(calls[2]["reranker"].params, {"reranker": "rrf", "k": 60})
        # 第二批 p-100 得分更高（0.95 > 0.40），跨批归并后应排在 p-0 之前
        self.assertEqual(found, [parents[1], parents[0]])

    def test_atomic_write_skips_unchanged_content(self):
        import os
        import tempfile
        from pathlib import Path

        from app.rag.pipeline import _atomic_write

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "clause.md"
            _atomic_write(target, "第一条 保险责任\n")
            past = 1_700_000_000
            os.utime(target, (past, past))
            _atomic_write(target, "第一条 保险责任\n")
            self.assertEqual(int(target.stat().st_mtime), past)
            _atomic_write(target, "第一条 保险责任（修订）\n")
            self.assertGreater(target.stat().st_mtime, past)
            self.assertEqual(target.read_text(encoding="utf-8"), "第一条 保险责任（修订）\n")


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
                events.append("manifest_saved" if "INSERT INTO rag_ingestion_manifest" in query else "lock_acquired")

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
            pipeline._input_hash = Mock(return_value="source-input")
            module.settings.rag = types.SimpleNamespace(embedding_model='test')
            child = types.SimpleNamespace(metadata={'parent_id': 'parent'}, page_content='body')
            pipeline._chunk = Mock(return_value=(["parent"], [child]))
            pipeline._vectors_match = Mock(return_value=True)
            pipeline._save_parent_chunks = save_parents
            pipeline._save_child_chunks = save_children
            await pipeline.ingest(types.SimpleNamespace(id=1, clause_name="a.pdf"))
        self.assertEqual(events, [
            "lock_acquired", "store_opened", "parents_committed",
            "children_saved", "manifest_saved", "store_closed", "lock_released",
        ])

    async def test_resume_after_partial_failure_checks_parents_vectors_and_source(self):
        import json
        from uuid import uuid4

        parents, vectors, manifest, writes = set(), [], {}, []
        source = ['first']

        class Connection:
            async def execute(self, statement, params):
                if 'INSERT INTO rag_ingestion_manifest' in statement:
                    manifest.update(content_hash=params['content_hash'], input_hash=params['input_hash'],
                                    parent_counts=json.loads(params['counts']))
                elif 'FROM rag_ingestion_manifest' in statement:
                    return types.SimpleNamespace(mappings=lambda: types.SimpleNamespace(first=lambda: manifest or None))
                elif 'FROM parent_chunks' in statement:
                    return types.SimpleNamespace(scalar_one=lambda: len(parents.intersection(map(str, params['parent_ids']))))

        @asynccontextmanager
        async def begin():
            yield Connection()

        class Client:
            def has_collection(self, _):
                return bool(vectors)

            def query(self, **kwargs):
                if kwargs['output_fields'] == ['count(*)']:
                    return [{'count(*)': len(vectors)}]
                return [{'parent_id': pid} for pid in vectors]

        @asynccontextmanager
        async def store():
            yield types.SimpleNamespace(client=Client(), collection_name='test')

        def chunk(markdown, product):
            parent = types.SimpleNamespace(id=uuid4())
            child = types.SimpleNamespace(metadata={'parent_id': str(parent.id)}, page_content=markdown)
            return [parent], [child, child]

        async def save_parents(rows):
            parents.update(str(row.id) for row in rows)

        def save_children(pid, children, store):
            writes.append(pid)
            if len(writes) == 1:
                raise RuntimeError('embedding failed')
            vectors[:] = [child.metadata['parent_id'] for child in children]

        deps = self.dependencies(types.SimpleNamespace(begin=begin), store)
        with load_source('offline_resume', 'app/rag/pipeline.py', deps) as module:
            module.settings.rag = types.SimpleNamespace(embedding_model='test')
            pipeline = module.RAGPipeline()
            pipeline._parse_and_optimize = lambda _: source[0]
            pipeline._input_hash = lambda _: source[0]
            pipeline._chunk = chunk
            pipeline._save_parent_chunks = save_parents
            pipeline._save_child_chunks = save_children
            product = types.SimpleNamespace(id=1, clause_name='a.pdf')
            with self.assertRaisesRegex(RuntimeError, 'embedding failed'):
                await pipeline.ingest(product, resume=True)
            self.assertTrue(parents)
            self.assertFalse(manifest)
            await pipeline.ingest(product, resume=True)
            await pipeline.ingest(product, resume=True)
            self.assertEqual(len(writes), 2)
            for damage in (vectors.pop, lambda: vectors.__setitem__(0, str(uuid4())), parents.clear,
                           vectors.clear, lambda: source.__setitem__(0, 'new')):
                damage()
                before = len(writes)
                await pipeline.ingest(product, resume=True)
                self.assertEqual(len(writes), before + 1)
                self.assertEqual(set(vectors), set(manifest['parent_counts']))
            await pipeline.ingest(product)
            self.assertEqual(len(writes), 8)

    async def test_parse_failure_never_opens_a_database_or_vector_store(self):
        engine = types.SimpleNamespace(begin=Mock())
        open_store = Mock()
        with load_source(
            "offline_pipeline", "app/rag/pipeline.py",
            self.dependencies(engine, open_store),
        ) as module:
            pipeline = module.RAGPipeline()
            pipeline._parse_and_optimize = Mock(side_effect=ValueError("parse failed"))
            pipeline._input_hash = Mock(return_value="source-input")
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

    async def test_candidate_write_never_deletes_the_published_vectors(self):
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
            module.RAGPipeline()._save_child_chunks(1, children, store)
        store.delete.assert_not_called()
        self.assertEqual(
            store.client.query.call_args.kwargs["consistency_level"], "Strong"
        )

    async def test_markdown_clause_skips_mineru_and_optimization_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "kb"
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
                pipeline._optimized_dir = root / "data" / "optimized"
                pipeline._mineru = Mock()
                pipeline._model = Mock()
                result = pipeline._parse_and_optimize("演示条款.md")

            self.assertEqual(result, body.strip())
            pipeline._mineru.extract.assert_not_called()
            pipeline._model.invoke.assert_not_called()
            optimized = root / "data" / "optimized" / "演示条款.md"
            self.assertEqual(optimized.read_text(encoding="utf-8"), body.strip())
            self.assertFalse((root / "data" / "parsed").exists())
            self.assertFalse((root / "cache").exists())

    async def test_pdf_clause_still_runs_optimization_model_and_only_saves_optimized(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "kb"
            clause_dir.mkdir(parents=True)
            (clause_dir / "a.pdf").write_bytes(b"dummy pdf")

            mineru_instance = Mock()
            mineru_instance.extract.return_value = types.SimpleNamespace(
                state="done", markdown="# 原始\n正文"
            )
            model_instance = Mock()
            model_instance.invoke.return_value = types.SimpleNamespace(
                content="  # 优化后\n正文  ", usage_metadata={"total_tokens": 10}
            )
            deps = self.dependencies(object(), Mock())
            deps["mineru"] = fake_module("mineru", MinerU=Mock(return_value=mineru_instance))
            deps["app.core.llm"] = fake_module(
                "app.core.llm",
                build_chat_model=Mock(return_value=model_instance),
                finish_reason_of=Mock(return_value="stop"),
                register_client_cleanup=Mock(),
            )
            deps["app.core.config"] = fake_module(
                "app.core.config",
                APP_ROOT=root,
                settings=types.SimpleNamespace(
                    llm=types.SimpleNamespace(clause_provider=None),
                    rag=types.SimpleNamespace(
                        mineru_token="valid-token",
                        optimized_dir=root / "data" / "optimized",
                        prefer_optimized=False,
                        optimization_max_tokens=1024,
                        parse_timeout=900,
                    ),
                ),
            )
            with load_source(
                "offline_pipeline", "app/rag/pipeline.py", deps
            ) as module:
                async with module.RAGPipeline() as pipeline:
                    result = pipeline._parse_and_optimize("a.pdf")

            self.assertEqual(result, "# 优化后\n正文")
            mineru_instance.extract.assert_called_once()
            model_instance.invoke.assert_called_once()
            optimized = root / "data" / "optimized" / "a.md"
            self.assertEqual(
                optimized.read_text(encoding="utf-8"), "# 优化后\n正文"
            )
            # 只保留 kb 与 optimized，不写 parsed/source_pdf 等多余目录
            self.assertEqual(
                sorted(p.name for p in (root / "data").iterdir()),
                ["kb", "optimized"],
            )

    async def test_markdown_clause_validates_content_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "kb"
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
                pipeline._optimized_dir = root / "data" / "optimized"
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

    def test_bundled_pdf_cache_pairs_match_sources_and_prompt(self):
        deps = self.dependencies(object(), Mock())
        with load_source("offline_pipeline", "app/rag/pipeline.py", deps) as module:
            pipeline = module.RAGPipeline(prefer_optimized=True)
            pipeline._optimized_dir = ROOT / "data" / "optimized"
            sources = list((ROOT / "data" / "kb").glob("*.pdf"))
            self.assertTrue(sources)
            for source in sources:
                with self.subTest(pdf=source.name):
                    self.assertTrue(pipeline._load_optimized_markdown(source, module._source_hash(source)))

    async def test_prefer_optimized_reuses_cached_markdown_without_mineru_or_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "kb"
            clause_dir.mkdir(parents=True)
            (clause_dir / "a.pdf").write_bytes(b"dummy pdf")
            optimized_dir = root / "data" / "optimized"
            optimized_dir.mkdir(parents=True)
            (optimized_dir / "a.md").write_text("  # 缓存条款\n已优化正文  ", encoding="utf-8")

            mineru_cls = Mock()
            build_model = Mock()
            deps = self.dependencies(object(), Mock())
            deps["mineru"] = fake_module("mineru", MinerU=mineru_cls)
            deps["app.core.llm"] = fake_module(
                "app.core.llm",
                build_chat_model=build_model,
                finish_reason_of=Mock(return_value="stop"),
                register_client_cleanup=Mock(),
            )
            deps["app.core.config"] = fake_module(
                "app.core.config",
                APP_ROOT=root,
                settings=types.SimpleNamespace(
                    llm=types.SimpleNamespace(clause_provider=None),
                    rag=types.SimpleNamespace(
                        mineru_token=None,
                        optimized_dir=optimized_dir,
                        prefer_optimized=False,
                        optimization_max_tokens=1024,
                        parse_timeout=900,
                    ),
                ),
            )
            with load_source(
                "offline_pipeline", "app/rag/pipeline.py", deps
            ) as module:
                async with module.RAGPipeline(prefer_optimized=True) as pipeline:
                    source = clause_dir / "a.pdf"
                    digest = module._source_hash(source)
                    self.assertIsNone(pipeline._load_optimized_markdown(source, digest))
                    pipeline._save_optimized_markdown(source, "# 缓存条款\n已优化正文", digest)
                    result = pipeline._parse_and_optimize("a.pdf")
                    source.write_bytes(b"changed pdf")
                    with self.assertRaisesRegex(ValueError, "MINERU_TOKEN"):
                        pipeline._parse_and_optimize("a.pdf")
                    source.write_bytes(b"dummy pdf")
                    (optimized_dir / "a.md").write_text("stale", encoding="utf-8")
                    self.assertIsNone(pipeline._load_optimized_markdown(source, digest))
                    (optimized_dir / "a.meta.json").write_text("{", encoding="utf-8")
                    self.assertIsNone(pipeline._load_optimized_markdown(source, digest))

            self.assertEqual(result, "# 缓存条款\n已优化正文")
            mineru_cls.assert_not_called()
            build_model.assert_not_called()

    async def test_prefer_optimized_falls_back_when_cache_missing_or_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "kb"
            clause_dir.mkdir(parents=True)
            (clause_dir / "a.pdf").write_bytes(b"dummy pdf")
            optimized_dir = root / "data" / "optimized"
            optimized_dir.mkdir(parents=True)
            (optimized_dir / "a.md").write_text("   \n", encoding="utf-8")

            model_instance = Mock()
            model_instance.invoke.return_value = types.SimpleNamespace(
                content="# 回退优化\n正文", usage_metadata={"total_tokens": 8}
            )
            mineru_instance = Mock()
            mineru_instance.extract.return_value = types.SimpleNamespace(
                state="done", markdown="# 原始解析\n正文"
            )
            mineru_cls = Mock(return_value=mineru_instance)
            deps = self.dependencies(object(), Mock())
            deps["mineru"] = fake_module("mineru", MinerU=mineru_cls)
            deps["app.core.llm"] = fake_module(
                "app.core.llm",
                build_chat_model=Mock(return_value=model_instance),
                finish_reason_of=Mock(return_value="stop"),
                register_client_cleanup=Mock(),
            )
            deps["app.core.config"] = fake_module(
                "app.core.config",
                APP_ROOT=root,
                settings=types.SimpleNamespace(
                    llm=types.SimpleNamespace(clause_provider=None),
                    rag=types.SimpleNamespace(
                        mineru_token="valid-token",
                        optimized_dir=optimized_dir,
                        prefer_optimized=True,
                        optimization_max_tokens=1024,
                        parse_timeout=900,
                    ),
                ),
            )
            with load_source(
                "offline_pipeline", "app/rag/pipeline.py", deps
            ) as module:
                async with module.RAGPipeline() as pipeline:
                    self.assertTrue(pipeline.prefer_optimized)
                    result = pipeline._parse_and_optimize("a.pdf")

            self.assertEqual(result, "# 回退优化\n正文")
            mineru_cls.assert_called_once_with("valid-token")
            mineru_instance.extract.assert_called_once()
            mineru_instance.close.assert_called_once()
            model_instance.invoke.assert_called_once()
            self.assertEqual(
                (optimized_dir / "a.md").read_text(encoding="utf-8"),
                "# 回退优化\n正文",
            )

    async def test_prefer_optimized_never_overrides_raw_markdown_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "kb"
            clause_dir.mkdir(parents=True)
            (clause_dir / "演示条款.md").write_text("# 最新原文\n正文", encoding="utf-8")
            optimized_dir = root / "data" / "optimized"
            optimized_dir.mkdir(parents=True)
            (optimized_dir / "演示条款.md").write_text("# 旧缓存\n旧内容", encoding="utf-8")

            deps = self.dependencies(object(), Mock())
            deps["app.core.config"] = fake_module(
                "app.core.config",
                APP_ROOT=root,
                settings=types.SimpleNamespace(
                    llm=types.SimpleNamespace(clause_provider=None),
                    rag=types.SimpleNamespace(
                        mineru_token=None,
                        optimized_dir=optimized_dir,
                        prefer_optimized=True,
                        optimization_max_tokens=1024,
                        parse_timeout=900,
                    ),
                ),
            )
            with load_source(
                "offline_pipeline", "app/rag/pipeline.py", deps
            ) as module:
                async with module.RAGPipeline(prefer_optimized=True) as pipeline:
                    result = pipeline._parse_and_optimize("演示条款.md")

            self.assertEqual(result, "# 最新原文\n正文")
            self.assertEqual(
                (optimized_dir / "演示条款.md").read_text(encoding="utf-8"),
                "# 最新原文\n正文",
            )

    async def test_mineru_token_is_validated_only_when_pdf_parse_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clause_dir = root / "data" / "kb"
            clause_dir.mkdir(parents=True)
            (clause_dir / "a.pdf").write_bytes(b"dummy pdf")
            (clause_dir / "b.md").write_text("# 演示\n内容", encoding="utf-8")

            mineru_cls = Mock()
            deps = self.dependencies(object(), Mock())
            deps["mineru"] = fake_module("mineru", MinerU=mineru_cls)
            deps["app.core.config"] = fake_module(
                "app.core.config",
                APP_ROOT=root,
                settings=types.SimpleNamespace(
                    llm=types.SimpleNamespace(clause_provider=None),
                    rag=types.SimpleNamespace(
                        mineru_token="   ",
                        optimized_dir=root / "data" / "optimized",
                        prefer_optimized=False,
                        optimization_max_tokens=1024,
                        parse_timeout=900,
                    ),
                ),
            )
            with load_source(
                "offline_pipeline", "app/rag/pipeline.py", deps
            ) as module:
                async with module.RAGPipeline() as pipeline:
                    # 仅导入 Markdown 不需要 MINERU_TOKEN
                    self.assertEqual(pipeline._parse_and_optimize("b.md"), "# 演示\n内容")
                    # 未缓存 PDF 进入实际解析时才校验 MINERU_TOKEN
                    with self.assertRaisesRegex(ValueError, "MINERU_TOKEN"):
                        pipeline._parse_and_optimize("a.pdf")

            mineru_cls.assert_not_called()

    def test_rag_settings_mineru_token_and_prefer_optimized_defaults(self):
        base_env = {
            "DASHSCOPE_API_KEY": "sk-offline",
        }
        with patch.dict("os.environ", base_env, clear=True):
            with load_source("offline_config", "app/core/config.py") as cfg_mod:
                rag_default = cfg_mod.RAGSettings(_env_file=None)
                app_cfg = cfg_mod.Settings(
                    _env_file=None,
                    app=cfg_mod.AppSettings(_env_file=None),
                    db=cfg_mod.DatabaseSettings(_env_file=None),
                    auth=cfg_mod.AuthSettings(_env_file=None),
                    agent=cfg_mod.AgentSettings(_env_file=None),
                    dashscope=cfg_mod.DashScopeSettings(_env_file=None),
                    llm=cfg_mod.LLMSettings(_env_file=None),
                    logging=cfg_mod.LoggingSettings(_env_file=None),
                    rag=rag_default,
                )
                self.assertEqual(app_cfg.app.name, "安心保")
                self.assertEqual(
                    app_cfg.dashscope.base_url,
                    "https://dashscope.aliyuncs.com/compatible-mode/v1",
                )
                self.assertEqual(
                    app_cfg.rag.embedding_model, "qwen3.7-text-embedding-flash"
                )
                self.assertEqual(
                    app_cfg.rag.reranker_model, "qwen3.7-text-rerank"
                )
                self.assertIsNone(app_cfg.rag.mineru_token)
                self.assertFalse(app_cfg.rag.prefer_optimized)

                cfg_blank = cfg_mod.RAGSettings(
                    _env_file=None,
                    MINERU_TOKEN="   ",
                    RAG_PREFER_OPTIMIZED="",
                    EMBEDDING_MODEL="text-embedding-v4",
                    RERANKER_MODEL="gte-rerank-v2",
                )
                self.assertIsNone(cfg_blank.mineru_token)
                self.assertFalse(cfg_blank.prefer_optimized)

                cfg_enabled = cfg_mod.RAGSettings(
                    _env_file=None,
                    MINERU_TOKEN="  tok-123  ",
                    RAG_PREFER_OPTIMIZED="true",
                    EMBEDDING_MODEL="text-embedding-v4",
                    RERANKER_MODEL="gte-rerank-v2",
                )
                self.assertEqual(cfg_enabled.mineru_token, "tok-123")
                self.assertTrue(cfg_enabled.prefer_optimized)


if __name__ == "__main__":
    unittest.main()
