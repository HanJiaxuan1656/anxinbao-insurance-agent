"""Offline PDF evidence: literal text, physical pages and immutable source bytes."""

from dataclasses import FrozenInstanceError
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from io import BytesIO
import importlib
import importlib.util
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch
import warnings

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadWarning
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject


def make_pdf(page_texts: list[str | None], *, password: str | None = None) -> bytes:
    """Create real Type1 PDF streams, including intentionally empty pages."""
    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    }))
    for text in page_texts:
        page = writer.add_blank_page(width=612, height=792)
        if text is None:
            continue
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 50 700 Td ({escaped}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    if password is not None:
        writer.encrypt(password)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


class PdfProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.pdf"
        self.cache = self.root / "cache"

    def module(self):
        self.assertIsNotNone(importlib.util.find_spec("app.rag.pdf_provenance"),
                             "PDF provenance module is not implemented")
        return importlib.import_module("app.rag.pdf_provenance")

    def write_pdf(self, texts=None, *, password=None):
        content = make_pdf(texts or ["NOT covered below age 18; limit 500000."], password=password)
        self.source.write_bytes(content)
        return content, sha256(content).hexdigest()

    def extract(self, *, texts=None, password=None):
        content, digest = self.write_pdf(texts, password=password)
        return self.module().extract_pdf_pages(
            self.source, expected_sha256=digest, cache_dir=self.cache), content

    def test_literal_text_and_hashes_are_preserved_in_frozen_values(self):
        original = "  NOT covered below age 18; limit 500000 not 50000. <sup>1</sup>  "
        document, content = self.extract(texts=[original])
        self.assertEqual(document.pages[0].text, original)
        self.assertEqual(document.pages[0].text_sha256, sha256(original.encode()).hexdigest())
        self.assertEqual(document.source_sha256, sha256(content).hexdigest())
        self.assertEqual(document.extractor_version, "pypdf:7.0.1")
        self.assertEqual(self.module().ORIGINAL_PROVENANCE_VERSION, "pdf_text_v1")
        self.assertIsInstance(document.pages, tuple)
        self.assertEqual(document.archive_path.read_bytes(), content)
        with self.assertRaises(FrozenInstanceError):
            document.pages[0].number = 7
        with self.assertRaises(FrozenInstanceError):
            document.source_sha256 = "0" * 64

    def test_page_numbers_are_physical_and_ignore_printed_footers(self):
        document, _ = self.extract(texts=["COVER Page 53 of 79", "NOT covered. Page 54 of 79"])
        self.assertEqual([page.number for page in document.pages], [1, 2])
        self.assertEqual(document.pages[0].text, "COVER Page 53 of 79")

    def test_any_blank_page_rejects_the_document(self):
        _, digest = self.write_pdf(["A valid clause", None])
        with self.assertRaisesRegex(ValueError, "(?i)(text|page|文本|页)"):
            self.module().extract_pdf_pages(self.source, expected_sha256=digest, cache_dir=self.cache)
        self.assertFalse((self.cache / "source_pdf" / f"{digest}.pdf").exists())

    def test_encrypted_document_is_rejected_without_trying_passwords(self):
        _, digest = self.write_pdf(password="private")
        with self.assertRaises(ValueError):
            self.module().extract_pdf_pages(self.source, expected_sha256=digest, cache_dir=self.cache)

    def test_source_hash_mismatch_is_rejected_before_archiving(self):
        self.write_pdf()
        with self.assertRaisesRegex(ValueError, "(?i)(hash|sha|哈希)"):
            self.module().extract_pdf_pages(self.source, expected_sha256="0" * 64, cache_dir=self.cache)
        self.assertFalse(self.cache.exists())

    def test_different_installed_extractor_cannot_claim_the_pinned_protocol(self):
        _, digest = self.write_pdf()
        with patch.object(self.module(), "_PYPDF_VERSION", "99.0.0", create=True):
            with self.assertRaisesRegex(ValueError, "(?i)(version|版本)"):
                self.module().extract_pdf_pages(self.source, expected_sha256=digest, cache_dir=self.cache)
        self.assertFalse(self.cache.exists())

    def test_source_is_read_once_and_the_same_snapshot_is_parsed_and_archived(self):
        content, digest = self.write_pdf(["NOT covered up to 500000"])
        module = self.module()
        reads = []
        read_bytes = Path.read_bytes

        def read_and_replace(path):
            data = read_bytes(path)
            if path == self.source:
                reads.append(path)
                path.write_bytes(make_pdf(["covered up to 50000"]))
            return data

        with patch.object(Path, "read_bytes", read_and_replace):
            document = module.extract_pdf_pages(self.source, expected_sha256=digest, cache_dir=self.cache)
        self.assertEqual(len(reads), 1)
        self.assertEqual(document.pages[0].text, "NOT covered up to 500000")
        self.assertEqual(document.archive_path.read_bytes(), content)
        self.assertNotEqual(self.source.read_bytes(), content)

    def test_archived_source_survives_source_file_replacement(self):
        document, content = self.extract()
        self.source.write_bytes(make_pdf(["a later source"]))
        archived = self.module().archived_pdf_path(document.source_sha256, cache_dir=self.cache)
        self.assertEqual(archived.read_bytes(), content)

    def test_reextracting_does_not_overwrite_a_corrupt_existing_archive(self):
        _, digest = self.write_pdf()
        target = self.cache / "source_pdf" / f"{digest}.pdf"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"tampered archive")
        with self.assertRaises(ValueError):
            self.module().extract_pdf_pages(self.source, expected_sha256=digest, cache_dir=self.cache)
        self.assertEqual(target.read_bytes(), b"tampered archive")

    def test_matching_existing_archive_is_reused(self):
        document, content = self.extract()
        second = self.module().extract_pdf_pages(
            self.source, expected_sha256=document.source_sha256, cache_dir=self.cache)
        self.assertEqual(second.archive_path, document.archive_path)
        self.assertEqual(second.archive_path.read_bytes(), content)

    def test_missing_or_tampered_archives_cannot_be_resolved(self):
        module = self.module()
        with self.assertRaises(FileNotFoundError):
            module.archived_pdf_path("a" * 64, cache_dir=self.cache)
        document, _ = self.extract()
        document.archive_path.write_bytes(b"not the original PDF")
        with self.assertRaises(ValueError):
            module.archived_pdf_path(document.source_sha256, cache_dir=self.cache)

    def test_digest_accepts_only_64_lowercase_hex_characters(self):
        module = self.module()
        for digest in ("../private", "A" * 64, "f" * 63, "g" * 64, "f" * 64 + ".pdf"):
            with self.subTest(digest=digest), self.assertRaises(ValueError):
                module.archived_pdf_path(digest, cache_dir=self.cache)

    def test_pdf_logger_decode_warning_rejects_nonempty_text(self):
        _, digest = self.write_pdf()
        module = self.module()
        real_reader = PdfReader

        def reader_with_warning(*args, **kwargs):
            logging.getLogger("pypdf._cmap").warning("Unable to decode font character map")
            return real_reader(*args, **kwargs)

        with patch.object(module, "PdfReader", side_effect=reader_with_warning):
            with self.assertRaisesRegex(ValueError, "(?i)(warning|decode|警告|解码)"):
                module.extract_pdf_pages(self.source, expected_sha256=digest, cache_dir=self.cache)

    def test_python_pdf_warning_rejects_nonempty_text(self):
        _, digest = self.write_pdf()
        module = self.module()
        real_reader = PdfReader

        def reader_with_warning(*args, **kwargs):
            warnings.warn("Incomplete PDF decoding", PdfReadWarning)
            return real_reader(*args, **kwargs)

        with patch.object(module, "PdfReader", side_effect=reader_with_warning):
            with self.assertRaisesRegex(ValueError, "(?i)(warning|decode|警告|解码)"):
                module.extract_pdf_pages(self.source, expected_sha256=digest, cache_dir=self.cache)

    def test_unrelated_warning_does_not_reject_valid_pdf(self):
        _, digest = self.write_pdf()
        module = self.module()
        real_reader = PdfReader

        def reader_with_unrelated_warnings(*args, **kwargs):
            warnings.warn("unclosed transport from background client", ResourceWarning)
            warnings.warn("deprecated client method", DeprecationWarning)
            return real_reader(*args, **kwargs)

        with patch.object(module, "PdfReader", side_effect=reader_with_unrelated_warnings):
            document = module.extract_pdf_pages(
                self.source, expected_sha256=digest, cache_dir=self.cache)
        self.assertEqual(len(document.pages), 1)
        self.assertTrue(document.archive_path.is_file())

    def test_background_thread_warning_does_not_reject_valid_pdf(self):
        _, digest = self.write_pdf()
        module = self.module()
        real_reader = PdfReader

        def reader_with_thread_warning(*args, **kwargs):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(
                    lambda: warnings.warn("unclosed socket", ResourceWarning)
                ).result()
            return real_reader(*args, **kwargs)

        with patch.object(module, "PdfReader", side_effect=reader_with_thread_warning):
            document = module.extract_pdf_pages(
                self.source, expected_sha256=digest, cache_dir=self.cache)
        self.assertEqual(len(document.pages), 1)

    def test_resource_warning_with_pypdf_filename_is_not_a_decode_warning(self):
        _, digest = self.write_pdf()
        module = self.module()
        real_reader = PdfReader

        def reader_with_misleading_filename(*args, **kwargs):
            # GC may emit a leaked-socket warning while a pypdf frame is on
            # the stack; filename alone must never count as pypdf origin.
            warnings.warn_explicit(
                "unclosed socket", ResourceWarning,
                filename="C:/site-packages/pypdf/_page.py", lineno=1,
            )
            return real_reader(*args, **kwargs)

        with patch.object(module, "PdfReader", side_effect=reader_with_misleading_filename):
            document = module.extract_pdf_pages(
                self.source, expected_sha256=digest, cache_dir=self.cache)
        self.assertEqual(len(document.pages), 1)

    def test_decode_warning_error_includes_actual_warning_text(self):
        _, digest = self.write_pdf()
        module = self.module()
        real_reader = PdfReader

        def reader_with_warning(*args, **kwargs):
            warnings.warn("font cmap broken on page 3", PdfReadWarning)
            return real_reader(*args, **kwargs)

        with patch.object(module, "PdfReader", side_effect=reader_with_warning):
            with self.assertRaisesRegex(ValueError, "font cmap broken on page 3"):
                module.extract_pdf_pages(
                    self.source, expected_sha256=digest, cache_dir=self.cache)

    def test_malformed_pdf_is_rejected(self):
        self.source.write_bytes(b"not a PDF")
        with self.assertRaises(ValueError):
            self.module().extract_pdf_pages(
                self.source, expected_sha256=sha256(b"not a PDF").hexdigest(), cache_dir=self.cache)

    def test_default_cache_is_resolved_relative_to_application_root(self):
        document, _ = self.extract()
        config = ModuleType("app.core.config")
        config.APP_ROOT = self.root
        config.settings = SimpleNamespace(rag=SimpleNamespace(cache_dir=Path("cache")))
        with patch.dict("sys.modules", {"app.core.config": config}):
            self.assertEqual(self.module().archived_pdf_path(document.source_sha256), document.archive_path)

    def test_archive_directory_symbolic_link_cannot_escape_the_cache(self):
        module = self.module()
        outside = self.root / "outside"
        outside.mkdir()
        self.cache.mkdir()
        try:
            (self.cache / "source_pdf").symlink_to(outside, target_is_directory=True)
        except OSError as error:
            self.skipTest(f"Directory symbolic links are unavailable: {error}")
        with self.assertRaises(ValueError):
            module.archived_pdf_path("a" * 64, cache_dir=self.cache)

    def test_concurrent_extractions_cannot_hide_decode_warnings(self):
        module = self.module()
        first_content, first_digest = self.write_pdf(["FIRST original source"])
        second_source = self.root / "second.pdf"
        second_content = make_pdf(["SECOND original source"])
        second_source.write_bytes(second_content)
        first_started, second_started, first_finished = Event(), Event(), Event()
        parser_logger = logging.getLogger("pypdf")
        previous_level = parser_logger.level
        parser_logger.setLevel(logging.ERROR)
        self.addCleanup(parser_logger.setLevel, previous_level)

        def reader_during_concurrent_parses(stream):
            if stream.getvalue() == first_content:
                first_started.set()
                second_started.wait(0.1)
            else:
                second_started.set()
                first_finished.wait(1)
                logging.getLogger("pypdf._cmap").warning("Incomplete concurrent font decoding")
            return PdfReader(stream)

        def first_extract():
            try:
                return module.extract_pdf_pages(self.source, expected_sha256=first_digest, cache_dir=self.cache)
            finally:
                first_finished.set()

        with patch.object(module, "PdfReader", side_effect=reader_during_concurrent_parses):
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(first_extract)
                self.assertTrue(first_started.wait(1))
                second = executor.submit(module.extract_pdf_pages, second_source,
                                         expected_sha256=sha256(second_content).hexdigest(), cache_dir=self.cache)
                self.assertEqual(first.result(timeout=3).pages[0].text, "FIRST original source")
                with self.assertRaisesRegex(ValueError, "(?i)(warning|decode|警告|解码)"):
                    second.result(timeout=3)


if __name__ == "__main__":
    unittest.main()
