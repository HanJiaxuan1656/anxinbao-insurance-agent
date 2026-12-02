"""Original PDF pages reach real chunking and citation events without rewriting."""

from hashlib import sha256
from functools import partial
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from app.agents import tools
from app.rag.pipeline import RAGPipeline
from app.rag import retriever
from app.rag.pdf_provenance import archived_pdf_path
from tests.test_pdf_provenance import make_pdf


class OriginalPagePipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_pdf_chunking_is_page_bound_and_never_initializes_model_clients(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            original = ["  NOT covered. Page 53 of 79. <sup>1</sup>  ",
                        "Waiting period: 90 days; NOT 30 days."]
            source = root / "clause.pdf"
            source.write_bytes(make_pdf(original))
            pipeline = RAGPipeline()
            with patch("app.rag.pipeline.settings.rag.cache_dir", root / "cache"):
                async with pipeline:
                    digest = sha256(source.read_bytes()).hexdigest()
                    with patch.object(pipeline, "_clause_path", return_value=source):
                        document = pipeline._read_source_pages("clause.pdf", expected_sha256=digest)
                    parents, children = pipeline._chunk(
                        document, SimpleNamespace(id=1, clause_name="clause.pdf"), revision_id=uuid4())
            self.assertEqual([parent.content for parent in parents], original)
            self.assertEqual([parent.page_number for parent in parents], [1, 2])
            by_id = {str(parent.id): parent for parent in parents}
            for child in children:
                self.assertIn(child.page_content, by_id[child.metadata["parent_id"]].content)
            with patch.object(retriever, "retrieve", AsyncMock(return_value=parents)), \
                    patch("app.agents.source_reuse.archived_pdf_path",
                          side_effect=partial(archived_pdf_path, cache_dir=root / "cache")) as archive_check, \
                    patch.object(tools, "emit_additional_info") as emit:
                result = json.loads(await tools.query_product_clause.ainvoke(
                    {"query": "waiting period", "product_id": 1}))
            self.assertEqual([value["content"] for value in result.values()], original)
            self.assertEqual([value["page_number"] for value in result.values()], [1, 2])
            emit.assert_called_once_with(result)
            archive_check.assert_called_once_with(digest)

    async def test_question_answering_drops_sources_with_a_missing_or_corrupt_archive(self):
        content = "Waiting period: 90 days."
        digest = sha256(make_pdf([content])).hexdigest()
        page = SimpleNamespace(id=uuid4(), revision_id=uuid4(), product_id=1, clause_name="a.pdf",
                               section_path=[], content=content, source_sha256=digest, page_number=1,
                               page_text_sha256=sha256(content.encode()).hexdigest(),
                               provenance_version="pdf_text_v1", extractor_version="pypdf:7.0.1")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "source_pdf" / f"{digest}.pdf"
            archive.parent.mkdir()
            for damaged in (None, b"altered archive"):
                with self.subTest(archive=damaged):
                    if damaged is not None:
                        archive.write_bytes(damaged)
                    with patch.object(retriever, "retrieve", AsyncMock(return_value=[page])), \
                            patch("app.agents.source_reuse.archived_pdf_path",
                                  side_effect=partial(archived_pdf_path, cache_dir=root)), \
                            patch.object(tools, "emit_additional_info") as emit:
                        result = await tools.query_product_clause.ainvoke({"query": "waiting period", "product_id": 1})
                    emit.assert_not_called()
                    self.assertIn("重新导入", result)

    async def test_legacy_or_corrupt_page_never_emits_a_normal_citation(self):
        legacy = SimpleNamespace(id=uuid4(), revision_id=uuid4(), product_id=1,
                                 clause_name="a.pdf", section_path=[], content="NOT covered.")
        corrupt = SimpleNamespace(**vars(legacy), source_sha256="a" * 64, page_number=1,
                                  page_text_sha256="b" * 64,
                                  provenance_version="pdf_text_v1", extractor_version="pypdf:7.0.1")
        with patch.object(retriever, "retrieve", AsyncMock(return_value=[legacy, corrupt])), \
                patch.object(tools, "emit_additional_info") as emit:
            result = await tools.query_product_clause.ainvoke({"query": "coverage", "product_id": 1})
        emit.assert_not_called()
        self.assertIn("重新导入", result)


if __name__ == "__main__":
    unittest.main()
