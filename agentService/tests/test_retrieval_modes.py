"""Offline retrieval ablations; no real environment, model or database."""

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_rag_lifecycle import fake_module, load_source, logging_dependency


class RetrievalModeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.parents = [
            SimpleNamespace(id="parent-1", product_id=7),
            SimpleNamespace(id="parent-2", product_id=7),
        ]
        self.repository = SimpleNamespace(
            list_active_parent_ids=AsyncMock(return_value=["parent-1", "parent-2"]),
            list_current_by_ids=AsyncMock(return_value=self.parents),
        )
        self.opened_sessions = []
        opened = self.opened_sessions

        class Session:
            async def __aenter__(self):
                opened.append(self)
                return self

            async def __aexit__(self, *args):
                return False

        self.dependencies = {
            "langchain_milvus": fake_module("langchain_milvus", Milvus=object),
            "pymilvus": fake_module(
                "pymilvus", Function=lambda **kwargs: SimpleNamespace(**kwargs),
                FunctionType=SimpleNamespace(RERANK="rerank"),
            ),
            "app.core.config": fake_module(
                "app.core.config", settings=SimpleNamespace(
                    rag=SimpleNamespace(reranker_model="offline-reranker")
                ),
            ),
            "app.infra.database": fake_module("app.infra.database", AsyncSessionFactory=Session),
            "app.rag.models": fake_module("app.rag.models", ParentChunk=object),
            "app.rag.repository": fake_module(
                "app.rag.repository", ParentChunkRepository=lambda _: self.repository,
            ),
            "app.core.logging": logging_dependency(),
        }
        self.store = SimpleNamespace(
            fields=["pk", "text", "dense", "sparse", "parent_id", "product_id"],
            _vector_field=["dense", "sparse"],
            search_params=[{"metric_type": "COSINE"}, {"metric_type": "BM25"}],
            collection_name="insurance_collection",
            timeout=17,
            embeddings=SimpleNamespace(aembed_query=AsyncMock(return_value=[0.1, 0.2])),
            aclient=SimpleNamespace(search=AsyncMock(return_value=[[
                {"id": 11, "distance": 0.9, "entity": {"parent_id": "parent-2", "product_id": 7}},
                {"id": 12, "distance": 0.8, "entity": {"parent_id": "parent-2", "product_id": 7}},
                {"id": 13, "distance": 0.7, "entity": {"parent_id": "parent-1", "product_id": 7}},
                {"id": 14, "distance": 0.6, "entity": {"parent_id": "outside-top-k", "product_id": 7}},
            ]])),
            asimilarity_search=AsyncMock(return_value=[
                SimpleNamespace(metadata={"parent_id": "parent-2"}),
                SimpleNamespace(metadata={"parent_id": "parent-2"}),
                SimpleNamespace(metadata={"parent_id": "parent-1"}),
            ]),
            client=SimpleNamespace(has_collection=Mock(return_value=True)),
        )

    def module(self):
        return load_source("offline_retrieval_modes", "app/rag/retriever.py", self.dependencies)

    async def test_default_retains_production_hybrid_model_reranking(self):
        with self.module() as module:
            result = await module.ParentChunkRetriever(self.store).retrieve("waiting period", 3, 7)
        self.assertEqual([p.id for p in result], ["parent-2", "parent-1"])
        kwargs = self.store.asimilarity_search.await_args.kwargs
        self.assertEqual({key: kwargs[key] for key in ("query", "k", "fetch_k", "expr")}, {
            "query": "waiting period", "k": 3, "fetch_k": 10,
            "expr": 'product_id == 7 and parent_id in ["parent-1", "parent-2"]',
        })
        self.assertEqual(kwargs["reranker"].params["reranker"], "model")
        self.store.aclient.search.assert_not_awaited()

    async def test_hybrid_uses_explicit_rrf_without_model_reranking(self):
        with self.module() as module:
            result = await module.ParentChunkRetriever(self.store).retrieve(
                "waiting period", 3, 7, mode="hybrid", fetch_k=12,
            )
        self.assertEqual([p.id for p in result], ["parent-2", "parent-1"])
        kwargs = self.store.asimilarity_search.await_args.kwargs
        self.assertEqual(kwargs["expr"], 'product_id == 7 and parent_id in ["parent-1", "parent-2"]')
        self.assertEqual((kwargs["k"], kwargs["fetch_k"]), (3, 12))
        self.assertEqual(kwargs["ranker_type"], "rrf")
        self.assertEqual(kwargs["ranker_params"], {"k": 60})
        self.assertNotIn("reranker", kwargs)
        self.store.aclient.search.assert_not_awaited()

    async def test_dense_search_uses_embedding_correct_metric_and_shared_parent_order(self):
        with self.module() as module:
            result = await module.ParentChunkRetriever(self.store).retrieve(
                "waiting period", 3, 7, mode="dense", fetch_k=12,
            )
        self.assertEqual([p.id for p in result], ["parent-2", "parent-1"])
        self.repository.list_current_by_ids.assert_awaited_once_with(["parent-2", "parent-1"])
        self.store.embeddings.aembed_query.assert_awaited_once_with("waiting period")
        kwargs = self.store.aclient.search.await_args.kwargs
        self.assertEqual(kwargs["collection_name"], "insurance_collection")
        self.assertEqual(kwargs["data"], [[0.1, 0.2]])
        self.assertEqual(kwargs["anns_field"], "dense")
        self.assertEqual(kwargs["search_params"], {"metric_type": "COSINE"})
        self.assertEqual(kwargs["filter"], 'product_id == 7 and parent_id in ["parent-1", "parent-2"]')
        self.assertEqual(kwargs["limit"], 12)
        self.assertIn("parent_id", kwargs["output_fields"])
        self.store.asimilarity_search.assert_not_awaited()

    async def test_bm25_never_calls_embedding_or_model_reranking(self):
        with self.module() as module:
            result = await module.ParentChunkRetriever(self.store).retrieve(
                "waiting period", 3, 7, mode="bm25", fetch_k=12,
            )
        self.assertEqual([p.id for p in result], ["parent-2", "parent-1"])
        kwargs = self.store.aclient.search.await_args.kwargs
        self.assertEqual(kwargs["data"], ["waiting period"])
        self.assertEqual(kwargs["anns_field"], "sparse")
        self.assertEqual(kwargs["search_params"], {"metric_type": "BM25"})
        self.assertEqual(kwargs["filter"], 'product_id == 7 and parent_id in ["parent-1", "parent-2"]')
        self.assertEqual(kwargs["limit"], 12)
        self.store.embeddings.aembed_query.assert_not_awaited()
        self.store.asimilarity_search.assert_not_awaited()

    async def test_single_vector_metrics_follow_field_names_not_fixed_positions(self):
        self.store._vector_field = ["sparse", "dense"]
        self.store.search_params = [{"metric_type": "BM25"}, {"metric_type": "IP"}]
        with self.module() as module:
            await module.ParentChunkRetriever(self.store).retrieve("q", 3, 7, mode="dense")
        self.assertEqual(self.store.aclient.search.await_args.kwargs["search_params"], {"metric_type": "IP"})

    async def test_empty_single_vector_result_does_not_hydrate_parents(self):
        self.store.aclient.search.return_value = [[]]
        with self.module() as module:
            result = await module.ParentChunkRetriever(self.store).retrieve("q", 3, 7, mode="bm25")
        self.assertEqual(result, [])
        self.assertEqual(len(self.opened_sessions), 1)
        self.repository.list_current_by_ids.assert_not_awaited()

    async def test_single_vector_service_failure_is_not_misreported_as_no_hit(self):
        self.store.aclient.search.side_effect = RuntimeError("offline simulated search failure")
        with self.module() as module:
            with self.assertRaisesRegex(RuntimeError, "simulated search failure"):
                await module.ParentChunkRetriever(self.store).retrieve("q", 3, 7, mode="bm25")
        self.assertEqual(len(self.opened_sessions), 1)
        self.repository.list_current_by_ids.assert_not_awaited()

    async def test_validation_rejects_invalid_modes_and_candidate_budgets_before_io(self):
        invalid = [
            {"mode": "unknown"}, {"mode": None}, {"k": 0}, {"k": -1},
            {"k": True}, {"k": 2.5}, {"k": "3"}, {"fetch_k": 2},
            {"fetch_k": True}, {"fetch_k": 3.5}, {"fetch_k": "10"},
            {"k": 1001, "fetch_k": 1001}, {"fetch_k": 1001},
        ]
        with self.module() as module:
            retriever = module.ParentChunkRetriever(self.store)
            for kwargs in invalid:
                with self.subTest(kwargs=kwargs):
                    arguments = {"k": 3, **kwargs}
                    with self.assertRaises(ValueError):
                        await retriever.retrieve("q", product_id=7, **arguments)
        self.store.asimilarity_search.assert_not_awaited()
        self.store.aclient.search.assert_not_awaited()
        self.store.embeddings.aembed_query.assert_not_awaited()
        self.assertEqual(self.opened_sessions, [])


class QueryOnlyVectorStoreTests(unittest.IsolatedAsyncioTestCase):
    def dependencies(self, *, collection_exists=True, indexed_fields=2):
        self.events = []
        events = self.events

        class SyncClient:
            def close(self):
                events.append("sync_closed")

            def has_collection(self, name):
                events.append("collection_checked")
                return collection_exists

        class AsyncClient:
            async def close(self):
                events.append("async_closed")

        class Store:
            def __init__(self, **kwargs):
                self._milvus_client = SyncClient()
                self._async_milvus_client = AsyncClient()
                self.client = self._milvus_client
                self.collection_name = kwargs["collection_name"]
                self._vector_field = kwargs["vector_field"]
                self.fields = []
                self.search_params = None
                self._init(partition_names=None, replica_number=1, timeout=None)

            def _init(self, **kwargs):
                events.append("normal_sdk_initialization")

            def _extract_fields(self):
                events.append("schema_read")
                self.fields = ["text", "dense", "sparse", "parent_id", "product_id"]

            def _create_search_params(self):
                events.append("indexes_read")
                self.search_params = [{} for _ in range(indexed_fields)]

            def _create_index(self):
                raise AssertionError("query-only construction must not create indexes")

            def _create_collection(self, *args):
                raise AssertionError("query-only construction must not create collections")

            def _load(self, **kwargs):
                raise AssertionError("query-only construction must not change loaded state")

        return {
            "langchain_community.embeddings": fake_module(
                "langchain_community.embeddings", DashScopeEmbeddings=Mock(),
            ),
            "langchain_milvus": fake_module(
                "langchain_milvus", Milvus=Store, BM25BuiltInFunction=Mock(),
            ),
            "app.core.config": fake_module(
                "app.core.config", settings=SimpleNamespace(
                    rag=SimpleNamespace(embedding_provider="dashscope", embedding_model="offline", milvus_url="http://offline", milvus_collection_name="offline_embedding_v2"),
                    dashscope=SimpleNamespace(api_key="offline-test"),
                ),
            ),
        }

    async def test_query_only_initialization_reads_schema_and_indexes_without_writes(self):
        with load_source("offline_query_store", "app/rag/vector_store.py", self.dependencies()) as module:
            async with module.open_vector_store(read_only=True) as store:
                self.assertEqual(store.collection_name, "offline_embedding_v2")
                self.assertEqual(len(store.search_params), 2)
        self.assertEqual(self.events, [
            "collection_checked", "schema_read", "indexes_read", "async_closed", "sync_closed",
        ])

    async def test_query_only_missing_collection_fails_instead_of_creating_it(self):
        with load_source(
            "offline_query_store", "app/rag/vector_store.py",
            self.dependencies(collection_exists=False),
        ) as module:
            with self.assertRaisesRegex(RuntimeError, "collection"):
                async with module.open_vector_store(read_only=True):
                    self.fail("missing collection cannot enter evaluation")
        self.assertEqual(self.events, ["collection_checked", "async_closed", "sync_closed"])

    async def test_query_only_missing_index_fails_and_closes_partial_clients(self):
        with load_source(
            "offline_query_store", "app/rag/vector_store.py", self.dependencies(indexed_fields=1),
        ) as module:
            with self.assertRaisesRegex(RuntimeError, "index"):
                async with module.open_vector_store(read_only=True):
                    self.fail("missing indexes cannot enter evaluation")
        self.assertEqual(self.events[-2:], ["async_closed", "sync_closed"])

    async def test_default_factory_keeps_normal_sdk_initialization(self):
        with load_source("offline_query_store", "app/rag/vector_store.py", self.dependencies()) as module:
            async with module.open_vector_store():
                pass
        self.assertEqual(self.events, ["normal_sdk_initialization", "async_closed", "sync_closed"])


class RealSdkStoreReuseTests(unittest.IsolatedAsyncioTestCase):
    async def test_bm25_hybrid_bm25_dense_reuses_real_sdk_without_schema_drift(self):
        # Keep real SDK schema inspection, hybrid request construction and
        # Document parsing. Only the service clients/embedding/PG are replaced.
        from langchain_milvus.vectorstores import milvus as sdk

        events = []

        class SyncClient:
            _using = "offline-real-sdk"

            def __init__(self, **kwargs):
                pass

            def has_collection(self, name):
                return True

            def describe_collection(self, name):
                return {"fields": [{"name": name} for name in (
                    "pk", "text", "dense", "sparse", "parent_id", "product_id",
                )]}

            def list_indexes(self, name):
                return ["dense", "sparse"]

            def describe_index(self, name, index):
                return {"field_name": index,
                        "index_type": "AUTOINDEX" if index == "dense" else "SPARSE_INVERTED_INDEX",
                        "metric_type": "COSINE" if index == "dense" else "BM25"}

            def load_collection(self, **kwargs):
                events.append("load_collection")

            def close(self):
                events.append("sync_closed")

            def __getattr__(self, name):
                raise AssertionError(f"Unexpected real SDK client call: {name}")

        class AsyncClient:
            def __init__(self, **kwargs):
                pass

            @staticmethod
            def hits():
                return [[{"id": 11, "distance": 0.8, "entity": {
                    "text": "offline clause", "parent_id": "p1", "product_id": 7,
                }}]]

            async def search(self, **kwargs):
                if kwargs["filter"] != 'product_id == 7 and parent_id in ["p1"]' or kwargs["limit"] != 10:
                    raise AssertionError("single-channel scope or candidate budget changed")
                if kwargs.get("consistency_level") != "Strong":
                    raise AssertionError("activated vectors require cross-client strong consistency")
                events.append(kwargs["anns_field"])
                return self.hits()

            async def hybrid_search(self, name, **kwargs):
                if kwargs.get("consistency_level") != "Strong":
                    raise AssertionError("SDK must forward the activated revision consistency level")
                requests = kwargs["reqs"]
                if [(request.anns_field, request.limit, request.expr) for request in requests] != [
                    ("dense", 10, 'product_id == 7 and parent_id in ["p1"]'),
                    ("sparse", 10, 'product_id == 7 and parent_id in ["p1"]'),
                ]:
                    raise AssertionError("hybrid scope or candidate budget changed")
                events.append("hybrid")
                return self.hits()

            async def close(self):
                events.append("async_closed")

            def __getattr__(self, name):
                raise AssertionError(f"Unexpected real SDK async client call: {name}")

        @asynccontextmanager
        async def session_factory():
            yield object()

        config = fake_module(
            "app.core.config", settings=SimpleNamespace(
                rag=SimpleNamespace(embedding_provider="dashscope", embedding_model="offline", milvus_url="http://offline", milvus_collection_name="offline_embedding_v2"),
                dashscope=SimpleNamespace(api_key="offline-test"),
            ),
        )
        embedding = SimpleNamespace(aembed_query=AsyncMock(return_value=[0.1, 0.2]))
        store_dependencies = {
            "app.core.config": config,
            "langchain_community.embeddings": fake_module(
                "langchain_community.embeddings", DashScopeEmbeddings=Mock(return_value=embedding),
            ),
        }
        retriever_dependencies = {
            "app.core.config": config,
            "app.core.logging": logging_dependency(),
            "app.infra.database": fake_module(
                "app.infra.database", AsyncSessionFactory=session_factory,
            ),
            "app.rag.models": fake_module("app.rag.models", ParentChunk=object),
            "app.rag.repository": fake_module(
                "app.rag.repository", ParentChunkRepository=lambda _: SimpleNamespace(
                    list_active_parent_ids=AsyncMock(return_value=["p1"]),
                    list_current_by_ids=AsyncMock(return_value=[SimpleNamespace(id="p1", product_id=7)]),
                ),
            ),
        }
        with (
            patch.object(sdk, "MilvusClient", SyncClient),
            patch.object(sdk, "AsyncMilvusClient", AsyncClient),
            load_source("offline_reused_real_store", "app/rag/vector_store.py", store_dependencies) as stores,
            load_source("offline_reused_real_retriever", "app/rag/retriever.py", retriever_dependencies) as retrievers,
        ):
            for read_only in (False, True):
                with self.subTest(read_only=read_only):
                    events.clear()
                    async with stores.open_vector_store(read_only=read_only) as store:
                        fields = list(store._vector_field)
                        params = deepcopy(store.search_params)
                        retriever = retrievers.ParentChunkRetriever(store)
                        for mode in ("bm25", "hybrid", "bm25", "dense"):
                            parents = await retriever.retrieve("offline query", 3, 7, mode=mode, fetch_k=10)
                            self.assertEqual([parent.id for parent in parents], ["p1"])
                        self.assertEqual(store._vector_field, fields)
                        self.assertEqual(store.search_params, params)
                    self.assertEqual(events.count("load_collection"), 0 if read_only else 1)
                    self.assertEqual(events[-2:], ["async_closed", "sync_closed"])


if __name__ == "__main__":
    unittest.main()
