"""Immutable PDF snapshots and literal, physically numbered text evidence.

This conservative first version refuses encrypted documents, any empty text
page (including genuinely blank pages), and parser warnings. OCR or rewritten
Markdown must never silently fill gaps in this evidence chain.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import logging
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import RLock
import warnings

from pypdf import PdfReader, __version__ as _PYPDF_VERSION
from pypdf.errors import PdfReadWarning


ORIGINAL_PROVENANCE_VERSION = "pdf_text_v1"
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
_EXTRACTION_LOCK = RLock()


@dataclass(frozen=True)
class PdfPage:
    number: int
    text: str
    text_sha256: str


@dataclass(frozen=True)
class PdfDocument:
    source_sha256: str
    archive_path: Path
    pages: tuple[PdfPage, ...]
    extractor_version: str = "pypdf:7.0.1"


def _validate_digest(source_sha256: str) -> None:
    if not isinstance(source_sha256, str) or not _SHA256_PATTERN.fullmatch(source_sha256):
        raise ValueError("PDF source SHA-256 must contain exactly 64 lowercase hexadecimal characters")


def _archive_location(source_sha256: str, cache_dir: Path | None) -> Path:
    _validate_digest(source_sha256)
    if cache_dir is None:
        # Import settings only for configured lookups, keeping extraction and
        # offline checks independent of application secrets or live services.
        from app.core.config import APP_ROOT, settings

        cache_dir = Path(settings.rag.cache_dir)
        if not cache_dir.is_absolute():
            cache_dir = APP_ROOT / cache_dir
    cache_root = Path(cache_dir).resolve()
    archive_root = (cache_root / "source_pdf").resolve()
    if not archive_root.is_relative_to(cache_root):
        raise ValueError("PDF archive directory escapes the configured cache directory")
    candidate = archive_root / f"{source_sha256}.pdf"
    if candidate.is_symlink():
        raise ValueError("PDF archive entries must not be symbolic links")
    resolved = candidate.resolve()
    if resolved.parent != archive_root:
        raise ValueError("PDF archive path escapes the archive directory")
    return resolved


def archived_pdf_path(source_sha256: str, *, cache_dir: Path | None = None) -> Path:
    """Resolve an existing hash-named PDF only after checking its actual bytes."""
    path = _archive_location(source_sha256, cache_dir)
    if not path.is_file():
        raise FileNotFoundError("Archived PDF is unavailable")
    if sha256(path.read_bytes()).hexdigest() != source_sha256:
        raise ValueError("Archived PDF SHA-256 mismatch; refusing altered source bytes")
    return path


def _archive_snapshot(content: bytes, source_sha256: str, cache_dir: Path) -> Path:
    target = _archive_location(source_sha256, cache_dir)
    if target.exists():
        return archived_pdf_path(source_sha256, cache_dir=cache_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with NamedTemporaryFile(mode="wb", prefix=f".{source_sha256}.", suffix=".tmp",
                                dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # An exclusive hard-link publication is atomic and cannot replace
            # an archive created by another importer after our existence check.
            os.link(temporary, target)
        except FileExistsError:
            pass
        return archived_pdf_path(source_sha256, cache_dir=cache_dir)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class _ParserWarnings(logging.Handler):
    """Collect pypdf logger records with their messages, not just a flag."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(f"{record.name}: {record.getMessage()}")


def _is_pdf_decoding_warning(warning: warnings.WarningMessage) -> bool:
    """Only warning categories defined by pypdf can invalidate literal page text.

    catch_warnings(record=True) is process-global: it also catches warnings
    emitted by unrelated threads (Milvus/Ollama clients, GC ResourceWarning).
    A warning's filename names whichever stack frame triggered the GC, so it
    can point inside pypdf even for a leaked socket; never use it as origin.
    Logger-side pypdf warnings are collected separately by _ParserWarnings.
    """
    module = (getattr(warning.category, "__module__", "") or "").lower()
    return issubclass(warning.category, PdfReadWarning) or module.startswith("pypdf")


def extract_pdf_pages(file_path: Path, *, expected_sha256: str, cache_dir: Path) -> PdfDocument:
    """Read once; extract and archive those exact bytes without text rewriting."""
    if _PYPDF_VERSION != "7.0.1":
        raise ValueError("PDF extractor version must be pypdf 7.0.1 for pdf_text_v1")
    _validate_digest(expected_sha256)
    content = Path(file_path).read_bytes()
    if sha256(content).hexdigest() != expected_sha256:
        raise ValueError("PDF source SHA-256 mismatch; source changed before extraction")

    pages: list[PdfPage] = []
    # Python 3.12 warning filters and logger levels are process-global. Keep
    # concurrent imports from restoring each other's capture configuration.
    with _EXTRACTION_LOCK:
        parser_logger = logging.getLogger("pypdf")
        previous_level = parser_logger.level
        parser_warnings = _ParserWarnings()
        parser_logger.addHandler(parser_warnings)
        parser_logger.setLevel(logging.WARNING)
        try:
            with warnings.catch_warnings(record=True) as caught_warnings:
                warnings.simplefilter("always")
                try:
                    reader = PdfReader(BytesIO(content))
                    if reader.is_encrypted:
                        raise ValueError("Encrypted PDFs cannot supply verified original text")
                    for number, page in enumerate(reader.pages, start=1):
                        text = page.extract_text()
                        if not isinstance(text, str) or not text.strip():
                            raise ValueError(f"PDF physical page {number} has no nonempty text; manual review is required")
                        pages.append(PdfPage(number=number, text=text,
                                             text_sha256=sha256(text.encode("utf-8")).hexdigest()))
                except ValueError:
                    raise
                except Exception as error:
                    raise ValueError("PDF text extraction failed; refusing unverified source text") from error
            decoding_warnings = list(parser_warnings.messages)
            unrelated_warnings: list[str] = []
            for item in caught_warnings:
                label = f"{item.category.__name__}: {item.message}"
                if _is_pdf_decoding_warning(item):
                    decoding_warnings.append(label)
                else:
                    unrelated_warnings.append(label)
            if unrelated_warnings:
                logging.getLogger(__name__).warning(
                    "提取期间收到 %d 条与 PDF 解码无关的 warning（已忽略），示例: %s",
                    len(unrelated_warnings), "; ".join(unrelated_warnings[:3]),
                )
            if decoding_warnings:
                # A nonempty text layer is not proof that font decoding was complete.
                raise ValueError(
                    "PDF text decoding emitted warnings; manual review is required: "
                    + "; ".join(decoding_warnings[:5])
                )
            if not pages:
                raise ValueError("PDF contains no physical pages with usable text")
        finally:
            parser_logger.removeHandler(parser_warnings)
            parser_logger.setLevel(previous_level)
            parser_warnings.close()

    archive_path = _archive_snapshot(content, expected_sha256, cache_dir)
    return PdfDocument(source_sha256=expected_sha256, archive_path=archive_path, pages=tuple(pages))
