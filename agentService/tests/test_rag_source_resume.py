"""RAG resume checks real input files before any paid parser/model work."""

import json
import tempfile
import types
import unittest
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import test_rag_lifecycle as helpers


class RAGSourceResumeTests(unittest.IsolatedAsyncioTestCase):
    @contextmanager
    def pipeline(self, *, prefer_optimized=False):
        state = types.SimpleNamespace(manifest={}, parents=set(), vectors=[], writes=0)

        class Connection:
            async def execute(self, statement, params):
                if 'INSERT INTO rag_ingestion_manifest' in statement:
                    state.manifest.update(
                        content_hash=params['content_hash'],
                        input_hash=params.get('input_hash'),
                        parent_counts=json.loads(params['counts']),
                    )
                elif 'FROM rag_ingestion_manifest' in statement:
                    return types.SimpleNamespace(mappings=lambda: types.SimpleNamespace(
                        first=lambda: dict(state.manifest) if state.manifest else None
                    ))
                elif 'FROM parent_chunks' in statement:
                    return types.SimpleNamespace(scalar_one=lambda: len(
                        state.parents.intersection(map(str, params['parent_ids']))
                    ))

        @asynccontextmanager
        async def begin():
            yield Connection()

        class Client:
            def has_collection(self, _):
                return bool(state.vectors)

            def query(self, **kwargs):
                if kwargs['output_fields'] == ['count(*)']:
                    return [{'count(*)': len(state.vectors)}]
                return [{'parent_id': parent_id} for parent_id in state.vectors]

        @asynccontextmanager
        async def store():
            yield types.SimpleNamespace(client=Client(), collection_name='offline')

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'data/kb').mkdir(parents=True)
            source = root / 'data/kb/a.pdf'
            source.write_bytes(b'original PDF')
            deps = helpers.PipelineTests().dependencies(types.SimpleNamespace(begin=begin), store)
            deps['app.core.config'].APP_ROOT = root
            deps['app.core.config'].settings.rag = types.SimpleNamespace(
                embedding_model='embedding-a', prefer_optimized=prefer_optimized,
                optimized_dir=root / 'durable-cache', parse_timeout=10,
                optimization_max_tokens=1024,
            )
            deps['app.core.config'].settings.llm = types.SimpleNamespace(
                provider='dashscope', clause_provider=None,
                dashscope_chat_model='optimizer-a',
            )
            with helpers.load_source('offline_source_resume', 'app/rag/pipeline.py', deps) as module:
                pipeline = module.RAGPipeline()
                pipeline._optimized_dir = root / 'durable-cache'
                pipeline._mineru = types.SimpleNamespace(extract=Mock(return_value=
                    types.SimpleNamespace(state='done', markdown='# Section\nOriginal text')
                ))
                pipeline._model = types.SimpleNamespace(invoke=Mock(return_value=
                    types.SimpleNamespace(content='# Section\nOptimized text', usage_metadata={})
                ))

                def chunk(markdown, product):
                    parent = types.SimpleNamespace(id=uuid4())
                    child = types.SimpleNamespace(
                        metadata={'parent_id': str(parent.id)}, page_content=markdown
                    )
                    return [parent], [child]

                async def save_parents(rows):
                    state.parents.update(str(row.id) for row in rows)

                def save_children(product_id, children, actual_store):
                    state.writes += 1
                    state.vectors[:] = [child.metadata['parent_id'] for child in children]

                pipeline._chunk = chunk
                pipeline._save_parent_chunks = save_parents
                pipeline._save_child_chunks = save_children
                yield module, pipeline, state, source

    async def test_complete_pdf_skips_parser_even_without_optimized_cache(self):
        with self.pipeline() as (_, pipeline, state, source):
            product = types.SimpleNamespace(id=1, clause_name=source.name)
            await pipeline.ingest(product, resume=True)
            for cached in pipeline._optimized_dir.iterdir():
                cached.unlink()
            pipeline._mineru.extract.side_effect = AssertionError('complete PDF must not be parsed')
            pipeline._model.invoke.side_effect = AssertionError('complete PDF must not be optimized')
            await pipeline.ingest(product, resume=True)
            self.assertEqual(state.writes, 1)

    async def test_changed_source_rebuilds_even_when_optimized_text_is_identical(self):
        with self.pipeline() as (_, pipeline, state, source):
            product = types.SimpleNamespace(id=1, clause_name=source.name)
            await pipeline.ingest(product, resume=True)
            source.write_bytes(b'changed PDF with the same model output')
            await pipeline.ingest(product, resume=True)
            self.assertEqual(state.writes, 2)

    async def test_processing_or_embedding_input_change_rebuilds(self):
        with self.pipeline() as (module, pipeline, state, source):
            product = types.SimpleNamespace(id=1, clause_name=source.name)
            await pipeline.ingest(product, resume=True)
            with patch.object(module, 'PROCESSING_VERSION', 'next-processing-version', create=True):
                await pipeline.ingest(product, resume=True)
                self.assertEqual(state.writes, 2)
                module.settings.rag.embedding_model = 'embedding-b'
                await pipeline.ingest(product, resume=True)
                self.assertEqual(state.writes, 3)

    async def test_optimizer_configuration_and_chunking_change_rebuild(self):
        with self.pipeline() as (module, pipeline, state, source):
            product = types.SimpleNamespace(id=1, clause_name=source.name)
            await pipeline.ingest(product, resume=True)
            module.settings.llm.dashscope_chat_model = 'optimizer-b'
            await pipeline.ingest(product, resume=True)
            self.assertEqual(state.writes, 2)
            module.settings.rag.optimization_max_tokens = 2048
            await pipeline.ingest(product, resume=True)
            self.assertEqual(state.writes, 3)
            with patch.object(module, 'CHUNK_SIZE', 250):
                await pipeline.ingest(product, resume=True)
                self.assertEqual(state.writes, 4)

    async def test_legacy_manifest_is_rebuilt_once(self):
        with self.pipeline() as (_, pipeline, state, source):
            product = types.SimpleNamespace(id=1, clause_name=source.name)
            await pipeline.ingest(product, resume=True)
            state.manifest.pop('input_hash', None)
            await pipeline.ingest(product, resume=True)
            self.assertEqual(state.writes, 2)
            pipeline._mineru.extract.side_effect = AssertionError('upgraded manifest must skip parser')
            await pipeline.ingest(product, resume=True)
            self.assertEqual(state.writes, 2)

    async def test_missing_parent_or_vector_rebuilds_with_unchanged_source(self):
        with self.pipeline() as (_, pipeline, state, source):
            product = types.SimpleNamespace(id=1, clause_name=source.name)
            await pipeline.ingest(product, resume=True)
            state.parents.clear()
            await pipeline.ingest(product, resume=True)
            self.assertEqual(state.writes, 2)
            state.vectors.clear()
            await pipeline.ingest(product, resume=True)
            self.assertEqual(state.writes, 3)

    async def test_valid_image_cache_is_visible_beside_empty_persistent_cache(self):
        with self.pipeline(prefer_optimized=True) as (module, pipeline, state, source):
            bundled = source.parent.parent / 'optimized'
            bundled.mkdir()
            markdown = '# Bundled\nVerified image text'
            (bundled / 'a.md').write_text(markdown, encoding='utf-8')
            (bundled / 'a.meta.json').write_text(json.dumps(
                module._cache_metadata(module._source_hash(source), markdown)
            ), encoding='utf-8')
            pipeline._mineru.extract.side_effect = AssertionError('image cache must remain visible')
            await pipeline.ingest(types.SimpleNamespace(id=1, clause_name=source.name), resume=True)
            self.assertEqual(state.writes, 1)

    async def test_invalid_persistent_cache_falls_back_to_verified_image_cache(self):
        with self.pipeline(prefer_optimized=True) as (module, pipeline, state, source):
            bundled = source.parent.parent / 'optimized'
            bundled.mkdir()
            markdown = '# Bundled\nVerified image text'
            (bundled / 'a.md').write_text(markdown, encoding='utf-8')
            (bundled / 'a.meta.json').write_text(json.dumps(
                module._cache_metadata(module._source_hash(source), markdown)
            ), encoding='utf-8')
            pipeline._optimized_dir.mkdir()
            (pipeline._optimized_dir / 'a.md').write_text('corrupt persistent text', encoding='utf-8')
            (pipeline._optimized_dir / 'a.meta.json').write_text('{}', encoding='utf-8')
            pipeline._mineru.extract.side_effect = AssertionError('valid image fallback must skip parser')
            await pipeline.ingest(types.SimpleNamespace(id=1, clause_name=source.name), resume=True)
            self.assertEqual(state.writes, 1)

    async def test_generated_persistent_cache_survives_pipeline_recreation(self):
        with self.pipeline(prefer_optimized=True) as (module, pipeline, state, source):
            product = types.SimpleNamespace(id=1, clause_name=source.name)
            await pipeline.ingest(product, resume=True)
            state.vectors.clear()
            recreated = module.RAGPipeline()
            recreated._optimized_dir = pipeline._optimized_dir
            recreated._mineru = types.SimpleNamespace(extract=Mock(
                side_effect=AssertionError('persistent cache must survive recreation')
            ))
            recreated._chunk = pipeline._chunk
            recreated._save_parent_chunks = pipeline._save_parent_chunks
            recreated._save_child_chunks = pipeline._save_child_chunks
            await recreated.ingest(product, resume=True)
            self.assertEqual(state.writes, 2)

    async def test_source_change_during_complete_check_is_not_marked_complete(self):
        with self.pipeline() as (_, pipeline, state, source):
            product = types.SimpleNamespace(id=1, clause_name=source.name)
            await pipeline.ingest(product, resume=True)
            original_check = pipeline._is_complete

            async def check_then_change(*args):
                complete = await original_check(*args)
                source.write_bytes(b'changed during validation')
                return complete

            pipeline._is_complete = check_then_change
            with self.assertRaises(ValueError):
                await pipeline.ingest(product, resume=True)
            self.assertEqual(state.writes, 1)
