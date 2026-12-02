"""Offline publication and current-evidence trust boundaries; no app settings/DB."""

from hashlib import sha256
import json
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from app.modules.product.models import Product
from app.rag.models import ClauseRevision, ParentChunk
from app.rag.repository import ParentChunkRepository


def page_manifest(parents):
    pages = [(page.page_number, page.page_text_sha256)
             for page in sorted(parents, key=lambda page: page.page_number)]
    return sha256(json.dumps(pages, separators=(",", ":")).encode("utf-8")).hexdigest()


class Results:
    def __init__(self, values):
        self.values = values

    def all(self):
        return self.values

    def one_or_none(self):
        return self.values[0] if self.values else None


class Session:
    """Return already-selected model values; cryptographic checks stay real."""
    def __init__(self, product, revision, parents):
        self.product, self.revision, self.parents = product, revision, parents
        self.statements = []
        self.flushed = False

    async def scalars(self, statement):
        self.statements.append(statement)
        entity = statement.column_descriptions[0].get("entity")
        if entity is Product:
            return Results([self.product])
        if entity is ClauseRevision:
            return Results([self.revision])
        if str(statement._raw_columns[0]) == "parent_chunks.id":
            return Results([page.id for page in self.parents])
        return Results(self.parents)

    async def scalar(self, statement):
        self.statements.append(statement)
        return len(self.parents)

    async def execute(self, statement):
        self.statements.append(statement)

    async def flush(self):
        self.flushed = True


class PdfProvenanceRepositoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        revision_id = uuid4()
        self.product = SimpleNamespace(id=7, clause_name="public.pdf", active_clause_revision_id=None)
        self.parents = [SimpleNamespace(
            id=uuid4(), product_id=7, revision_id=revision_id, clause_name="public.pdf",
            source_sha256="a" * 64, page_number=number,
            page_text_sha256=sha256(content.encode("utf-8")).hexdigest(),
            provenance_version="pdf_text_v1", extractor_version="pypdf:7.0.1", content=content,
        ) for number, content in enumerate(("NOT covered below 18; limit 500000.", "Benefit is not 50000."), 1)]
        self.revision = SimpleNamespace(
            id=revision_id, product_id=7, clause_name="public.pdf", source_sha256="a" * 64,
            content_sha256=page_manifest(self.parents), parent_count=2, child_count=3,
            page_count=2, provenance_version="pdf_text_v1", extractor_version="pypdf:7.0.1",
        )
        self.session = Session(self.product, self.revision, self.parents)
        self.repository = ParentChunkRepository(self.session)

    async def publish(self):
        await self.repository.publish_revision(
            7, self.revision.id, expected_active_revision_id=None, clause_name="public.pdf")

    async def test_legacy_revision_cannot_be_published_as_original_evidence(self):
        self.revision.provenance_version = None
        self.revision.extractor_version = None
        self.revision.page_count = None
        with self.assertRaises(ValueError):
            await self.publish()
        self.assertIsNone(self.product.active_clause_revision_id)
        self.assertFalse(self.session.flushed)

    async def test_publication_rejects_altered_numbers_and_negation(self):
        for content in ("covered below 18; limit 500000.", "NOT covered below 18; limit 50000."):
            with self.subTest(content=content):
                self.parents[0].content = content
                self.product.active_clause_revision_id = None
                with self.assertRaises(ValueError):
                    await self.publish()
                self.assertIsNone(self.product.active_clause_revision_id)

    async def test_publication_rejects_incomplete_or_mismatched_page_metadata(self):
        for field, bad in (("source_sha256", "b" * 64), ("source_sha256", None),
                           ("provenance_version", None), ("provenance_version", "markdown_v1"),
                           ("extractor_version", "pypdf:6.0"), ("page_text_sha256", None),
                           ("page_number", 0), ("clause_name", "foreign.pdf"), ("product_id", 8)):
            original = getattr(self.parents[0], field)
            with self.subTest(field=field, bad=bad):
                setattr(self.parents[0], field, bad)
                self.product.active_clause_revision_id = None
                with self.assertRaises(ValueError):
                    await self.publish()
                self.assertIsNone(self.product.active_clause_revision_id)
            setattr(self.parents[0], field, original)

    async def test_publication_requires_every_physical_page_exactly_once(self):
        self.parents[1].page_number = 1
        with self.assertRaises(ValueError):
            await self.publish()
        self.parents[1].page_number = 3
        with self.assertRaises(ValueError):
            await self.publish()

    async def test_publication_rejects_parent_count_and_page_count_disagreement(self):
        self.revision.page_count = 3
        with self.assertRaises(ValueError):
            await self.publish()

    async def test_publication_rejects_a_manifest_not_built_from_the_literal_pages(self):
        self.revision.content_sha256 = "f" * 64
        with self.assertRaises(ValueError):
            await self.publish()

    async def test_complete_original_pages_publish_regardless_of_database_row_order(self):
        self.parents.reverse()
        await self.publish()
        self.assertEqual(self.product.active_clause_revision_id, self.revision.id)
        self.assertTrue(self.session.flushed)

    async def test_current_results_and_allowed_vector_ids_exclude_legacy_or_tampered_pages(self):
        self.parents[0].content = "covered below 18; limit 50000."
        for field in ("source_sha256", "page_number", "page_text_sha256", "provenance_version", "extractor_version"):
            setattr(self.parents[1], field, None)
        self.assertEqual(await self.repository.list_current_by_ids([str(page.id) for page in self.parents]), [])
        self.assertEqual(await self.repository.list_active_parent_ids(7), [])

    async def test_current_results_keep_literal_content_and_validate_its_page_hash(self):
        result = await self.repository.list_current_by_ids([str(page.id) for page in self.parents], lock_products=True)
        self.assertEqual(result, self.parents)
        self.assertEqual(await self.repository.list_active_parent_ids(7), [str(page.id) for page in self.parents])

    def test_current_query_matches_original_metadata_to_active_revision_and_refreshes_rows(self):
        statement = self.repository._current_chunks()
        sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        for part in ("parent_chunks.source_sha256 = clause_revisions.source_sha256",
                     "parent_chunks.provenance_version = clause_revisions.provenance_version",
                     "parent_chunks.extractor_version = clause_revisions.extractor_version",
                     "parent_chunks.page_number <= clause_revisions.page_count", "pdf_text_v1", "pypdf:7.0.1"):
            self.assertIn(part, sql)
        self.assertTrue(statement.get_execution_options().get("populate_existing"))

    def test_models_define_nullable_legacy_columns_and_complete_provenance_constraints(self):
        required = {
            ParentChunk: {"source_sha256", "page_number", "page_text_sha256", "provenance_version", "extractor_version"},
            ClauseRevision: {"page_count", "provenance_version", "extractor_version"},
        }
        for model, names in required.items():
            with self.subTest(model=model.__name__):
                self.assertTrue(names.issubset(model.__table__.columns.keys()))
                self.assertTrue(all(model.__table__.columns[name].nullable for name in names))
        self.assertIn("chk_clause_revision_pdf_provenance", {c.name for c in ClauseRevision.__table__.constraints})
        self.assertIn("chk_parent_chunk_pdf_provenance", {c.name for c in ParentChunk.__table__.constraints})
        self.assertIn("uq_parent_chunks_revision_page", {c.name for c in ParentChunk.__table__.constraints})

    def test_migration_exists_without_rewriting_legacy_rows(self):
        root = Path(__file__).resolve().parents[2]
        path = root / "deploy/postgres/migrations/V18__pdf_original_provenance.sql"
        self.assertTrue(path.is_file(), "PDF provenance migration is missing")
        sql = path.read_text(encoding="utf-8")
        self.assertIn("ADD COLUMN IF NOT EXISTS", sql)
        self.assertIn("chk_clause_revision_pdf_provenance", sql)
        self.assertIn("chk_parent_chunk_pdf_provenance", sql)
        self.assertNotRegex(re.sub(r"--[^\n]*", "", sql), r"(?i)\b(?:UPDATE|DELETE|INSERT)\b")

    def test_model_constraints_match_both_fresh_and_upgrade_sql(self):
        root = Path(__file__).resolve().parents[2]
        paths = [root / "deploy/postgres/migrations/V18__pdf_original_provenance.sql",
                 root / "deploy/postgres/init/02-init-agent-schema.sql"]
        for model, name in ((ClauseRevision, "chk_clause_revision_pdf_provenance"),
                            (ParentChunk, "chk_parent_chunk_pdf_provenance")):
            constraint = next(c for c in model.__table__.constraints if c.name == name)
            expected = re.sub(r"\s+", "", str(constraint.sqltext))
            for path in paths:
                with self.subTest(model=model.__name__, path=path.name):
                    sql = path.read_text(encoding="utf-8")
                    marker = f"ADD CONSTRAINT {name} CHECK ("
                    start = sql.index(marker) + len(marker)
                    depth, end = 1, start
                    while depth:
                        if sql[end] == "(":
                            depth += 1
                        elif sql[end] == ")":
                            depth -= 1
                        end += 1
                    actual = re.sub(r"\s+", "", sql[start:end - 1])
                    self.assertEqual(actual, expected)


if __name__ == "__main__":
    unittest.main()
