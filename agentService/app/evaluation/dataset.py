"""Validation and source auditing for stable, PDF-backed evidence labels."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path


def normalize_text(text: str) -> str:
    """Ignore layout whitespace and full-width typography, preserving punctuation."""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _nonempty(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def positive_integer(value: object, field: str) -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f"{field} must be a positive integer")
    return value


def validate_case(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError("case must be an object")
    for field in ("id", "query", "category", "clause_name"):
        _nonempty(value.get(field), field)
    positive_integer(value.get("product_id"), "product_id")
    name = value["clause_name"]
    if "/" in name or "\\" in name or name in {".", ".."} or not name.lower().endswith(".pdf"):
        raise ValueError("clause_name must be a PDF filename without a path")
    if not isinstance(value.get("source_sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", value["source_sha256"]):
        raise ValueError("source_sha256 must identify the source PDF")
    status = value.get("review_status")
    if status not in {"pending", "approved"}:
        raise ValueError("review_status must be pending or approved")
    if status == "approved":
        _nonempty(value.get("reviewer"), "reviewer / 人工复核人")
        try:
            date.fromisoformat(value.get("reviewed_at", ""))
        except (TypeError, ValueError) as error:
            raise ValueError("reviewed_at must be an ISO review date") from error
    evidence = value.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        raise ValueError("evidence must contain at least one annotated passage")
    identifiers, texts = set(), set()
    for passage in evidence:
        if not isinstance(passage, dict):
            raise ValueError("evidence must contain objects")
        identifier = _nonempty(passage.get("id"), "evidence.id")
        text = normalize_text(_nonempty(passage.get("text"), "evidence.text"))
        if len(text) < 12:
            raise ValueError("evidence.text needs at least 12 non-whitespace characters")
        if identifier in identifiers or text in texts:
            raise ValueError("duplicate evidence identifier or text")
        identifiers.add(identifier)
        texts.add(text)
        if passage.get("page") is not None:
            positive_integer(passage["page"], "evidence.page")
    return value


def load_cases(path: str | Path, *, allow_pending: bool = False) -> list[dict]:
    cases, identifiers = [], set()
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            value = validate_case(json.loads(line))
        except (ValueError, TypeError) as error:
            raise ValueError(f"dataset line {line_number}: {error}") from error
        if value["id"] in identifiers:
            raise ValueError(f"duplicate case id at line {line_number}: {value['id']}")
        identifiers.add(value["id"])
        cases.append(value)
    if not cases:
        raise ValueError("dataset must not be empty")
    pending = sum(item["review_status"] == "pending" for item in cases)
    if pending and not allow_pending:
        raise ValueError(f"{pending} cases are pending 人工复核; use --allow-pending only for provisional experiments")
    return cases


def dataset_summary(cases: list[dict]) -> dict:
    questions = Counter(normalize_text(item["query"]) for item in cases)
    passages = Counter((item["source_sha256"], normalize_text(passage["text"]))
                       for item in cases for passage in item["evidence"])
    return {
        "case_count": len(cases),
        "document_count": len({item["source_sha256"] for item in cases}),
        "product_count": len({item["product_id"] for item in cases}),
        "review_status": dict(Counter(item["review_status"] for item in cases)),
        "categories": dict(sorted(Counter(item["category"] for item in cases).items())),
        "duplicate_question_count": sum(count - 1 for count in questions.values()),
        "reused_evidence_count": sum(count - 1 for count in passages.values()),
    }


def audit_sources(cases: list[dict], source_root: Path,
                  *, verify_pdf: bool = False) -> dict:
    """Check immutable PDF identity; optionally audit exact physical-page evidence."""
    reader_type = None
    if verify_pdf:
        try:
            from pypdf import PdfReader
        except ImportError as error:
            raise ValueError("--verify-pdf requires optional pypdf in the current environment") from error
        reader_type = PdfReader
    sources, issues = {}, []
    for item in cases:
        name = item["clause_name"]
        if name not in sources:
            path = source_root / name
            if not path.is_file():
                sources[name] = {"sha256": None, "pages": None}
            else:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                pages = [normalize_text(page.extract_text() or "") for page in reader_type(path).pages] if reader_type else None
                sources[name] = {"sha256": digest, "pages": pages}
        source = sources[name]
        if source["sha256"] != item["source_sha256"]:
            issues.append({"case_id": item["id"], "issue": "source_missing_or_hash_mismatch"})
            continue
        for passage in item["evidence"]:
            quote = normalize_text(passage["text"])
            if verify_pdf:
                page = passage.get("page")
                pages = source["pages"]
                if page is None or page > len(pages) or quote not in pages[page - 1]:
                    issues.append({"case_id": item["id"], "evidence_id": passage["id"], "issue": "quote_missing_from_annotated_pdf_page"})
    return {"document_count": len(sources), "pdf_pages_verified": verify_pdf,
            "issue_count": len(issues), "issues": issues}
