"""Public PDF snapshots are served only by validated content identity."""

from hashlib import sha256
import importlib
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from test_pdf_provenance import make_pdf


class ClauseDocumentRouterTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.cache = self.root / "data" / "cache"
        config = ModuleType("app.core.config")
        config.APP_ROOT = self.root
        config.settings = SimpleNamespace(rag=SimpleNamespace(cache_dir=Path("data/cache")))
        self.config_patch = patch.dict("sys.modules", {"app.core.config": config})
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)

    def client(self):
        try:
            spec = importlib.util.find_spec("app.modules.clause_document.router")
        except ModuleNotFoundError:
            spec = None
        self.assertIsNotNone(spec, "Clause PDF route is not implemented")
        router_module = importlib.import_module("app.modules.clause_document.router")
        app = FastAPI()
        app.include_router(router_module.router)
        client = TestClient(app)
        self.addCleanup(client.close)
        return client

    def archive(self):
        content = make_pdf(["NOT covered below 18; max 500000"])
        digest = sha256(content).hexdigest()
        target = self.cache / "source_pdf" / f"{digest}.pdf"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return content, digest, target

    def test_pdf_is_returned_inline_with_nosniff_and_original_bytes(self):
        content, digest, _ = self.archive()
        response = self.client().get(f"/api/v1/clauses/{digest}/pdf")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, content)
        self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertIn("inline", response.headers["content-disposition"])
        self.assertNotIn("http", response.headers["content-disposition"])

    def test_missing_archive_returns_404(self):
        response = self.client().get(f"/api/v1/clauses/{'a' * 64}/pdf")
        self.assertEqual(response.status_code, 404)

    def test_tampered_archive_is_never_returned(self):
        _, digest, target = self.archive()
        target.write_bytes(b"SECRET TAMPERED CONTENT")
        response = self.client().get(f"/api/v1/clauses/{digest}/pdf")
        self.assertIn(response.status_code, (409, 422))
        self.assertNotIn(b"SECRET TAMPERED CONTENT", response.content)

    def test_noncanonical_hashes_and_path_traversal_are_rejected(self):
        client = self.client()
        for digest in ("A" * 64, "f" * 63, "g" * 64, "..%2F..%2Fprivate", "..%5C..%5Cprivate"):
            with self.subTest(digest=digest):
                response = client.get(f"/api/v1/clauses/{digest}/pdf")
                self.assertIn(response.status_code, (404, 422))

    def test_archive_replaced_after_path_validation_is_not_returned(self):
        _, digest, target = self.archive()
        client = self.client()
        router_module = importlib.import_module("app.modules.clause_document.router")
        original_lookup = router_module.archived_pdf_path

        def replace_after_validation(value):
            path = original_lookup(value)
            target.write_bytes(b"REPLACED AFTER VALIDATION")
            return path

        with patch.object(router_module, "archived_pdf_path", side_effect=replace_after_validation):
            response = client.get(f"/api/v1/clauses/{digest}/pdf")
        self.assertEqual(response.status_code, 409)
        self.assertNotIn(b"REPLACED AFTER VALIDATION", response.content)


if __name__ == "__main__":
    unittest.main()
