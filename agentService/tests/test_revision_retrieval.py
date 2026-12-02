"""Offline active-revision retrieval regressions; no external services."""

import json
from types import SimpleNamespace
import unittest

from test_rag_lifecycle import fake_module, load_source, logging_dependency


class RevisionRetrievalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.product_id = 7
        self.active_revision = "current"
        self.parents = [
            SimpleNamespace(id="old-parent", product_id=7, revision_id="old"),
            SimpleNamespace(id="prepared-parent", product_id=7, revision_id="prepared"),
            SimpleNamespace(id="foreign-parent", product_id=8, revision_id="current"),
            SimpleNamespace(id="current-parent", product_id=7, revision_id="current"),
            SimpleNamespace(id="current-parent-2", product_id=7, revision_id="current"),
        ]
        self.open_sessions = 0
        self.events = []
        self.filters = []
        self.switch_during_search = False
        self.ignore_vector_filter = False
        self.require_strong_consistency = False
        test = self

        class Session:
            async def __aenter__(self):
                test.open_sessions += 1
                test.events.append("sql_open")
                return self

            async def __aexit__(self, *args):
                test.open_sessions -= 1
                test.events.append("sql_close")
                return False

        class Repository:
            async def list_active_parent_ids(self, product_id):
                test.events.append("active_ids")
                return [
                    p.id for p in test.parents
                    if p.product_id == product_id and p.revision_id == test.active_revision
                ]

            async def list_current_by_ids(self, ids, *, lock_products=False):
                test.events.append("current_parents")
                return [
                    p for p in test.parents
                    if p.id in ids and p.revision_id == test.active_revision
                ]

            async def list_by_ids(self, ids):
                # The old retrieval path reads every revision indiscriminately.
                return [p for p in test.parents if p.id in ids]

        def ranked_ids(expression, limit, consistency_level):
            test.assertEqual(test.open_sessions, 0, "SQL session held during vector request")
            test.events.append("vector_search")
            test.filters.append(expression)
            if test.require_strong_consistency and consistency_level != "Strong":
                return []
            candidates = test.parents
            if not test.ignore_vector_filter:
                # Model the existing Milvus product_id and parent_id metadata filters.
                product_filter, *parent_filter = expression.split(" and parent_id in ", 1)
                product_id = int(product_filter.removeprefix("product_id == "))
                candidates = [p for p in candidates if p.product_id == product_id]
                if parent_filter:
                    allowed = json.loads(parent_filter[0])
                    candidates = [p for p in candidates if p.id in allowed]
            if test.switch_during_search:
                test.active_revision = "replacement"
            return [p.id for p in candidates[:limit]]

        async def hybrid_search(*, expr, k, consistency_level=None, **kwargs):
            return [
                SimpleNamespace(metadata={"parent_id": parent_id})
                for parent_id in ranked_ids(expr, k, consistency_level)
            ]

        async def single_search(*, filter, limit, consistency_level=None, **kwargs):
            return [[
                {"entity": {"parent_id": parent_id, "product_id": 7}}
                for parent_id in ranked_ids(filter, limit, consistency_level)
            ]]

        async def embed_query(query):
            test.assertEqual(test.open_sessions, 0, "SQL session held during embedding request")
            test.events.append("embed")
            return [0.1, 0.2]

        def has_collection(name):
            test.events.append("schema_lookup")
            return False

        self.store = SimpleNamespace(
            fields=["text", "dense", "sparse", "parent_id", "product_id"],
            _vector_field=["dense", "sparse"],
            search_params=[{"metric_type": "COSINE"}, {"metric_type": "BM25"}],
            collection_name="insurance_collection",
            timeout=17,
            embeddings=SimpleNamespace(aembed_query=embed_query),
            aclient=SimpleNamespace(search=single_search),
            asimilarity_search=hybrid_search,
            client=SimpleNamespace(has_collection=has_collection),
        )
        self.dependencies = {
            "langchain_milvus": fake_module("langchain_milvus", Milvus=object),
            "pymilvus": fake_module(
                "pymilvus", Function=lambda **kwargs: SimpleNamespace(**kwargs),
                FunctionType=SimpleNamespace(RERANK="rerank"),
            ),
            "app.core.config": fake_module(
                "app.core.config", settings=SimpleNamespace(
                    rag=SimpleNamespace(reranker_model="offline-reranker"),
                ),
            ),
            "app.infra.database": fake_module("app.infra.database", AsyncSessionFactory=Session),
            "app.rag.models": fake_module("app.rag.models", ParentChunk=object),
            "app.rag.repository": fake_module(
                "app.rag.repository", ParentChunkRepository=lambda _: Repository(),
            ),
            "app.core.logging": logging_dependency(),
        }

    def module(self):
        return load_source("offline_revision_retrieval", "app/rag/retriever.py", self.dependencies)

    async def test_all_modes_recall_current_parent_before_old_vectors_fill_top_k(self):
        with self.module() as module:
            for mode in ("dense", "bm25", "hybrid", "hybrid_rerank"):
                with self.subTest(mode=mode):
                    result = await module.ParentChunkRetriever(self.store).retrieve(
                        "waiting period", 1, 7, mode=mode, fetch_k=1,
                    )
                    self.assertEqual([p.id for p in result], ["current-parent"])
        self.assertEqual(self.filters, [
            'product_id == 7 and parent_id in ["current-parent", "current-parent-2"]',
        ] * 4)

    async def test_no_active_revision_skips_schema_embedding_and_vector_requests(self):
        self.active_revision = None
        self.store.fields = []
        self.store.search_params = None
        with self.module() as module:
            for mode in ("dense", "bm25", "hybrid", "hybrid_rerank"):
                with self.subTest(mode=mode):
                    result = await module.ParentChunkRetriever(self.store).retrieve(
                        "q", 1, 7, mode=mode, fetch_k=1,
                    )
                    self.assertEqual(result, [])
        self.assertEqual(self.events, ["sql_open", "active_ids", "sql_close"] * 4)

    async def test_all_modes_can_read_activated_vectors_written_by_another_client(self):
        self.require_strong_consistency = True
        with self.module() as module:
            for mode in ("dense", "bm25", "hybrid", "hybrid_rerank"):
                with self.subTest(mode=mode):
                    result = await module.ParentChunkRetriever(self.store).retrieve(
                        "q", 1, 7, mode=mode, fetch_k=1,
                    )
                    self.assertEqual([p.id for p in result], ["current-parent"])

    async def test_revision_switch_during_each_mode_discards_recalled_old_snapshot(self):
        self.switch_during_search = True
        with self.module() as module:
            for mode in ("dense", "bm25", "hybrid", "hybrid_rerank"):
                with self.subTest(mode=mode):
                    self.active_revision = "current"
                    result = await module.ParentChunkRetriever(self.store).retrieve(
                        "q", 1, 7, mode=mode, fetch_k=1,
                    )
                    self.assertEqual(result, [])
        self.assertEqual(self.events.count("active_ids"), 4)
        self.assertEqual(self.events.count("current_parents"), 4)

    async def test_unexpected_old_prepared_and_foreign_vector_hits_are_discarded(self):
        self.ignore_vector_filter = True
        with self.module() as module:
            for mode in ("dense", "bm25", "hybrid", "hybrid_rerank"):
                with self.subTest(mode=mode):
                    result = await module.ParentChunkRetriever(self.store).retrieve(
                        "q", 5, 7, mode=mode, fetch_k=5,
                    )
                    self.assertEqual([p.id for p in result], ["current-parent", "current-parent-2"])

    async def test_invalid_product_ids_are_rejected_before_any_io(self):
        with self.module() as module:
            retriever = module.ParentChunkRetriever(self.store)
            for product_id in (0, -1, True, 7.0, "7", "7 or product_id > 0", None):
                with self.subTest(product_id=product_id):
                    with self.assertRaises(ValueError):
                        await retriever.retrieve("q", 1, product_id, fetch_k=1)
        self.assertEqual(self.events, [])


if __name__ == "__main__":
    unittest.main()
