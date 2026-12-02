"""Tests for fixed-evidence answer evaluation; no live provider calls."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.evaluation.answer_benchmark import (
    build_answer_report,
    build_review_template,
    parse_model_response,
    validate_answer_cases,
    validate_review_rows,
)
from app.evaluation.answer_live import generate_answers


def case(case_id="case-1", **overrides):
    value = {
        "id": case_id,
        "query": "等待期多长，复效后从哪天起算？",
        "product_id": 1,
        "clause_name": "example.pdf",
        "category": "waiting_period",
        "product_category": "critical_illness",
        "review_status": "approved",
        "reviewer": "reviewer-a",
        "reviewed_at": "2026-12-01",
        "source_sha256": "a" * 64,
        "evidence": [{"id": "e1", "text": "合同生效日或复效日（以较迟者为准）起180日为等待期。", "page": 3}],
        "answer_rubric": {
            "facts": ["等待期为180日"],
            "conditions": ["复效后以复效日与合同生效日中较迟者起算"],
            "required_citations": ["e1"],
        },
    }
    value.update(overrides)
    return value


def model_response(answer, citations, usage=None):
    content = json.dumps({"answer": answer, "citations": citations}, ensure_ascii=False)
    return SimpleNamespace(content=content, usage_metadata=usage, response_metadata={})


def result(case_id="case-1", **overrides):
    value = {
        "case_id": case_id,
        "status": "ok",
        "raw_response": json.dumps({"answer": "等待期为180日。", "citations": [{"evidence_id": "e1", "quote": "合同生效日或复效日（以较迟者为准）起180日为等待期。"}]}, ensure_ascii=False),
        "answer": "等待期为180日。",
        "citations": [{"evidence_id": "e1", "quote": "合同生效日或复效日（以较迟者为准）起180日为等待期。"}],
        "citation_issues": [],
        "latency_ms": 12.0,
        "usage": {"input_tokens": 20, "output_tokens": 18, "total_tokens": 38},
        "usage_status": "available",
        "error_type": None,
    }
    value.update(overrides)
    return value


class AnswerDatasetTests(unittest.TestCase):
    def test_answer_cases_require_explicit_rubric_and_valid_citations(self):
        self.assertEqual(validate_answer_cases([case()])[0]["id"], "case-1")
        for invalid in (
            case(answer_rubric={"facts": [], "conditions": [], "required_citations": ["e1"]}),
            case(answer_rubric={"facts": ["x"], "conditions": [], "required_citations": ["missing"]}),
            case(review_status="approved", reviewer="", reviewed_at="2026-12-01"),
            case(review_status="approved", reviewer="reviewer-a", reviewed_at="not-a-date"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_answer_cases([invalid])

    def test_duplicate_case_ids_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "duplicate|重复"):
            validate_answer_cases([case(), case()])


class AnswerGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_case_gets_one_request_and_missing_usage_stays_unknown(self):
        class FakeModel:
            def __init__(self):
                self.calls = []

            async def ainvoke(self, messages, **kwargs):
                self.calls.append(messages)
                return model_response("等待期为180日。", [{"evidence_id": "e1", "quote": "180日为等待期"}])

        model = FakeModel()
        rows = await generate_answers([case()], model, timeout=2)

        self.assertEqual(len(model.calls), 1)
        self.assertEqual(rows[0]["status"], "ok")
        self.assertEqual(rows[0]["usage"], None)
        self.assertEqual(rows[0]["usage_status"], "missing")
        self.assertEqual(rows[0]["citation_issues"], [])

    async def test_completed_case_is_checkpointed_before_next_case(self):
        class FakeModel:
            async def ainvoke(self, messages, **kwargs):
                return model_response("180日。", [{"evidence_id": "e1", "quote": "180日为等待期"}])

        checkpoints = []
        await generate_answers([case("one"), case("two")], FakeModel(), timeout=2,
                               on_result=checkpoints.append)

        self.assertEqual([item["case_id"] for item in checkpoints], ["one", "two"])

    async def test_invalid_reference_is_recorded_as_structural_issue(self):
        class FakeModel:
            async def ainvoke(self, messages, **kwargs):
                return model_response("答案", [{"evidence_id": "e9", "quote": "无关内容"}])

        rows = await generate_answers([case()], FakeModel(), timeout=2)

        self.assertEqual(rows[0]["citation_issues"], ["unknown_evidence_id:e9"])

    async def test_malformed_model_output_is_retained_for_human_review(self):
        class FakeModel:
            async def ainvoke(self, messages, **kwargs):
                return SimpleNamespace(content="not json", usage_metadata=None, response_metadata={})

        rows = await generate_answers([case()], FakeModel(), timeout=2)

        self.assertEqual(rows[0]["status"], "ok")
        self.assertEqual(rows[0]["raw_response"], "not json")
        self.assertEqual(rows[0]["citation_issues"], ["response_not_json"])
        self.assertIsNone(rows[0]["answer"])

    async def test_provider_error_text_is_not_persisted(self):
        class FailingModel:
            async def ainvoke(self, messages, **kwargs):
                raise RuntimeError("private endpoint response body")

        rows = await generate_answers([case()], FailingModel(), timeout=2)

        self.assertEqual(rows[0]["status"], "error")
        self.assertEqual(rows[0]["error_type"], "RuntimeError")
        self.assertNotIn("private endpoint", json.dumps(rows))

    async def test_timeout_is_not_retried(self):
        class SlowModel:
            def __init__(self):
                self.calls = 0

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                await asyncio.sleep(0.03)

        model = SlowModel()
        rows = await generate_answers([case()], model, timeout=0.001)

        self.assertEqual(model.calls, 1)
        self.assertEqual(rows[0]["status"], "error")
        self.assertEqual(rows[0]["error_type"], "TimeoutError")
        self.assertIsNone(rows[0]["raw_response"])

    def test_response_parser_rejects_non_json_and_malformed_schema(self):
        for raw in ("not json", '{"answer":"x","citations":[]}',
                    '{"answer":"x","citations":[{"evidence_id":"e1","quote":"不匹配"}]}'):
            parsed = parse_model_response(raw, case())
            self.assertFalse(parsed["valid"])


class HumanScoringTests(unittest.TestCase):
    def test_unreviewed_items_stay_in_accuracy_denominator(self):
        cases = [case("one"), case("two")]
        rows = [result("one"), result("two")]
        reviews = [{
            "case_id": "one", "grounding": 2, "citation": 2, "conditions": 2,
            "reviewer": "human-reviewer", "reviewed_at": "2026-12-02", "notes": "",
        }]

        report = build_answer_report(cases, rows, reviews)

        self.assertEqual(report["summary"]["case_count"], 2)
        self.assertEqual(report["summary"]["reviewed_count"], 1)
        self.assertEqual(report["summary"]["review_coverage_rate"], 0.5)
        self.assertEqual(report["summary"]["fully_correct_count"], 1)
        self.assertEqual(report["summary"]["strict_accuracy"], 0.5)

    def test_invalid_or_unattributed_human_scores_are_rejected(self):
        for review in (
            {"case_id": "case-1", "grounding": 3, "citation": 2, "conditions": 2,
             "reviewer": "reviewer", "reviewed_at": "2026-12-02", "notes": ""},
            {"case_id": "case-1", "grounding": 2, "citation": 2, "conditions": 2,
             "reviewer": "", "reviewed_at": "2026-12-02", "notes": ""},
            {"case_id": "unknown", "grounding": None, "citation": None, "conditions": None,
             "reviewer": "", "reviewed_at": "", "notes": ""},
        ):
            with self.subTest(review=review), self.assertRaises(ValueError):
                validate_review_rows([review], [case()])

    def test_review_template_leaves_all_human_fields_blank(self):
        template = build_review_template([case()], [result()])
        self.assertEqual(template[0]["grounding"], None)
        self.assertEqual(template[0]["reviewer"], "")
        self.assertEqual(template[0]["reviewed_at"], "")

    def test_review_template_and_score_keep_run_link_and_unreviewed_denominator(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_answer.py"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "cases.jsonl"
            dataset.write_text(json.dumps(case(), ensure_ascii=False) + "\n", encoding="utf-8")
            digest = hashlib.sha256(dataset.read_bytes()).hexdigest()
            run = root / "run.json"
            run.write_text(json.dumps({
                "schema_version": 1, "benchmark_type": "fixed_evidence_answer", "status": "completed",
                "dataset_sha256": digest, "case_ids": ["case-1"], "provider": "dashscope",
                "model": "test-model", "prompt_version": "test-v1", "prompt_sha256": "b" * 64,
                "results": [result()],
            }, ensure_ascii=False), encoding="utf-8")
            review_output = root / "review-package"
            template = subprocess.run(
                [sys.executable, "-B", str(script), "review-template", "--dataset", str(dataset),
                 "--results", str(run), "--out", str(review_output)],
                capture_output=True, encoding="utf-8", errors="replace", timeout=15,
            )
            self.assertEqual(template.returncode, 0, template.stderr)
            envelope = json.loads((review_output / "reviews.json").read_text(encoding="utf-8"))
            self.assertEqual(envelope["reviews"][0]["grounding"], None)
            self.assertEqual(envelope["reviews"][0]["reviewer"], "")

            report_output = root / "report"
            scored = subprocess.run(
                [sys.executable, "-B", str(script), "score", "--dataset", str(dataset),
                 "--results", str(run), "--reviews", str(review_output / "reviews.json"),
                 "--out", str(report_output)],
                capture_output=True, encoding="utf-8", errors="replace", timeout=15,
            )
            self.assertEqual(scored.returncode, 0, scored.stderr)
            report = json.loads((report_output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["review_coverage_rate"], 0.0)
            self.assertEqual(report["summary"]["strict_accuracy"], 0.0)
            self.assertEqual(report["provenance"]["model"], "test-model")


class AnswerEvaluationCliTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_answer.py"

    def test_pending_cases_are_rejected_before_model_setup_or_output_creation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "cases.jsonl"
            item = case(review_status="pending")
            item.pop("reviewer")
            item.pop("reviewed_at")
            dataset.write_text(json.dumps(item, ensure_ascii=False) + "\n", encoding="utf-8")
            output = root / "must-not-exist"

            process = subprocess.run(
                [sys.executable, "-B", str(self.script), "run", "--dataset", str(dataset),
                 "--out", str(output), "--limit", "1"],
                capture_output=True, encoding="utf-8", errors="replace", timeout=15,
            )

            self.assertEqual(process.returncode, 2)
            self.assertFalse(output.exists())
            self.assertIn("pending", process.stderr)

    def test_score_rejects_dataset_hash_mismatch_without_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "cases.jsonl"
            dataset.write_text(json.dumps(case(), ensure_ascii=False) + "\n", encoding="utf-8")
            run = root / "run.json"
            run.write_text(json.dumps({"schema_version": 1, "benchmark_type": "fixed_evidence_answer",
                                      "status": "completed", "dataset_sha256": "wrong",
                                      "case_ids": ["case-1"], "results": [result()]}), encoding="utf-8")
            reviews = root / "reviews.jsonl"
            reviews.write_text("", encoding="utf-8")
            output = root / "report"

            process = subprocess.run(
                [sys.executable, "-B", str(self.script), "score", "--dataset", str(dataset),
                 "--results", str(run), "--reviews", str(reviews), "--out", str(output)],
                capture_output=True, encoding="utf-8", errors="replace", timeout=15,
            )

            self.assertEqual(process.returncode, 2)
            self.assertFalse(output.exists())

    def test_live_model_factory_sets_provider_retry_count_to_zero(self):
        from app.core.llm import build_chat_model

        with patch("app.core.llm.settings") as settings, patch("app.core.llm.init_chat_model") as initializer:
            settings.llm.dashscope_chat_model = "example-model"
            settings.dashscope.api_key = "test-key"
            settings.dashscope.base_url = "https://example.invalid/v1"

            build_chat_model("dashscope", max_retries=0)

        self.assertEqual(initializer.call_args.kwargs["max_retries"], 0)


if __name__ == "__main__":
    unittest.main()
