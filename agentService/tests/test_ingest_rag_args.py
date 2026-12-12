"""Offline regressions for scripts/ingest_rag.py argument handling."""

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
def load_ingest_script(products):
    logger = types.SimpleNamespace(info=Mock(), warning=Mock(), exception=Mock())

    class Repository:
        def __init__(self, session):
            self.session = session

        async def find_by_category(self):
            return list(products)

    @asynccontextmanager
    async def session_factory():
        yield object()

    dependencies = {
        "dotenv": fake_module("dotenv", load_dotenv=Mock()),
        "sqlalchemy": fake_module(
            "sqlalchemy",
            select=lambda *columns: types.SimpleNamespace(
                limit=lambda n: ("SELECT", columns, n)
            ),
        ),
        "app.core.config": fake_module(
            "app.core.config",
            settings=types.SimpleNamespace(
                logging=types.SimpleNamespace(level="INFO")
            ),
        ),
        "app.core.logging": fake_module(
            "app.core.logging",
            configure_logging=Mock(),
            get_logger=lambda _: logger,
        ),
        "app.infra.database": fake_module(
            "app.infra.database",
            AsyncSessionFactory=session_factory,
            close_database=AsyncMock(),
        ),
        "app.modules.product.models": fake_module(
            "app.modules.product.models", Product=object
        ),
        "app.modules.product.repository": fake_module(
            "app.modules.product.repository", ProductRepository=Repository
        ),
        "app.rag.models": fake_module(
            "app.rag.models",
            ParentChunk=types.SimpleNamespace(id="parent_chunk_id"),
        ),
        "app.rag.pipeline": fake_module("app.rag.pipeline", RAGPipeline=object),
    }
    spec = importlib.util.spec_from_file_location(
        "offline_ingest_rag", ROOT / "scripts" / "ingest_rag.py"
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"offline_ingest_rag": module, **dependencies}):
        spec.loader.exec_module(module)
        yield module


class ParseProductIdsTests(unittest.TestCase):
    def test_none_and_blank_mean_import_everything(self):
        with load_ingest_script([]) as module:
            self.assertIsNone(module.parse_product_ids(None))
            self.assertIsNone(module.parse_product_ids("  "))

    def test_single_id_comma_list_and_range(self):
        with load_ingest_script([]) as module:
            self.assertEqual(module.parse_product_ids("13"), [13])
            self.assertEqual(module.parse_product_ids("13,15,20"), [13, 15, 20])
            self.assertEqual(
                module.parse_product_ids("13-24"), list(range(13, 25))
            )
            self.assertEqual(
                module.parse_product_ids(" 13 - 15 , 20, 20 "), [13, 14, 15, 20]
            )

    def test_invalid_fragments_are_rejected(self):
        with load_ingest_script([]) as module:
            for raw in ["abc", "1-", "-3", "0", "5-3", "1-2000", "1,,x", "1.5"]:
                with self.subTest(raw=raw):
                    with self.assertRaises(ValueError):
                        module.parse_product_ids(raw)

    def test_arg_parser_default_is_no_filter(self):
        with load_ingest_script([]) as module:
            args = module.build_arg_parser().parse_args([])
            self.assertIsNone(args.product_ids)
            self.assertIsNone(args.prefer_optimized)
            self.assertFalse(args.if_empty)
            args = module.build_arg_parser().parse_args(
                ["--product-ids", "13-24", "--prefer-optimized", "--if-empty"]
            )
            self.assertEqual(args.product_ids, "13-24")
            self.assertTrue(args.prefer_optimized)
            self.assertTrue(args.if_empty)
            args = module.build_arg_parser().parse_args(["--no-prefer-optimized"])
            self.assertFalse(args.prefer_optimized)


class MainPipelineWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_main_forwards_prefer_optimized_to_pipeline(self):
        products = [types.SimpleNamespace(id=13, name="a")]
        created_options = []

        class FakePipeline:
            def __init__(self, *, prefer_optimized=None):
                created_options.append(prefer_optimized)
                self.prefer_optimized = bool(prefer_optimized)
                self.ingest = AsyncMock()

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

        with load_ingest_script(products) as module:
            with patch.object(module, "RAGPipeline", FakePipeline):
                await module.main([13], prefer_optimized=True)

        self.assertEqual(created_options, [True])

    async def test_has_existing_knowledge_checks_parent_chunk_presence(self):
        @asynccontextmanager
        async def nonempty_session():
            yield types.SimpleNamespace(
                execute=AsyncMock(
                    return_value=types.SimpleNamespace(scalar_one_or_none=lambda: "uuid-1")
                )
            )

        @asynccontextmanager
        async def empty_session():
            yield types.SimpleNamespace(
                execute=AsyncMock(
                    return_value=types.SimpleNamespace(scalar_one_or_none=lambda: None)
                )
            )

        with load_ingest_script([]) as module:
            with patch.object(module, "AsyncSessionFactory", nonempty_session):
                self.assertTrue(await module.has_existing_knowledge())
            with patch.object(module, "AsyncSessionFactory", empty_session):
                self.assertFalse(await module.has_existing_knowledge())

    async def test_main_skips_pipeline_when_if_empty_and_data_exists(self):
        pipeline_cls = Mock()
        with load_ingest_script([types.SimpleNamespace(id=13, name="a")]) as module:
            with (
                patch.object(module, "has_existing_knowledge", AsyncMock(return_value=True)),
                patch.object(module, "RAGPipeline", pipeline_cls),
            ):
                await module.main(None, prefer_optimized=True, if_empty=True)

        pipeline_cls.assert_not_called()

    async def test_main_runs_pipeline_when_if_empty_and_database_is_empty(self):
        products = [types.SimpleNamespace(id=13, name="a")]
        ingested_ids = []

        class FakePipeline:
            def __init__(self, *, prefer_optimized=None):
                self.prefer_optimized = bool(prefer_optimized)

            async def ingest(self, product):
                ingested_ids.append(product.id)

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return None

        with load_ingest_script(products) as module:
            with (
                patch.object(module, "has_existing_knowledge", AsyncMock(return_value=False)),
                patch.object(module, "RAGPipeline", FakePipeline),
            ):
                await module.main(None, prefer_optimized=True, if_empty=True)

        self.assertEqual(ingested_ids, [13])


class FindAllProductsTests(unittest.IsolatedAsyncioTestCase):
    async def test_without_filter_returns_all_active_products(self):
        products = [
            types.SimpleNamespace(id=1, name="a"),
            types.SimpleNamespace(id=2, name="b"),
        ]
        with load_ingest_script(products) as module:
            result = await module.find_all_products()
        self.assertEqual([p.id for p in result], [1, 2])

    async def test_filter_keeps_requested_order_and_rejects_missing(self):
        products = [
            types.SimpleNamespace(id=13, name="a"),
            types.SimpleNamespace(id=14, name="b"),
            types.SimpleNamespace(id=24, name="c"),
        ]
        with load_ingest_script(products) as module:
            result = await module.find_all_products([24, 13])
            self.assertEqual([p.id for p in result], [13, 24])
            with self.assertRaisesRegex(ValueError, "不存在或非 active"):
                await module.find_all_products([13, 999])


if __name__ == "__main__":
    unittest.main()
