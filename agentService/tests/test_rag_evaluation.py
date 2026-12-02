"""Behavior tests for the offline, dependency-free RAG benchmark."""

import asyncio
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.evaluation.dataset import audit_sources, load_cases, validate_case
from app.evaluation.benchmark import build_report, render_markdown, run_benchmark


def case(case_id="case-1", **overrides):
    value = {
        "id": case_id, "query": "合同的等待期和意外伤害例外如何规定？",
        "product_id": 1, "clause_name": "example.pdf",
        "category": "waiting_period", "review_status": "pending",
        "source_sha256": "a" * 64,
        "evidence": [
            {"id": "e1", "text": "本合同生效之日起九十日内为等待期。", "page": 3},
            {"id": "e2", "text": "因意外伤害导致的保险事故不受等待期限制。", "page": 3},
        ],
    }
    value.update(overrides)
    return value


def chunk(chunk_id, content, **overrides):
    value = {"id": chunk_id, "product_id": 1, "clause_name": "example.pdf",
             "content": content, "section_path": ["保险责任"]}
    value.update(overrides)
    return value


def row(case_id="case-1", mode="dense", retrieved=None, **overrides):
    value = {"case_id": case_id, "mode": mode, "latency_ms": 10.0,
             "retrieved": retrieved or [], "error": None}
    value.update(overrides)
    return value


class DatasetTests(unittest.TestCase):
    def test_pending_labels_cannot_silently_become_official_results(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            path.write_text(json.dumps(case(), ensure_ascii=False) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "pending|复核"):
                load_cases(path)
            self.assertEqual(len(load_cases(path, allow_pending=True)), 1)

    def test_approved_labels_need_an_identifiable_review_record(self):
        with self.assertRaisesRegex(ValueError, "reviewer|复核"):
            validate_case(case(review_status="approved"))
        validate_case(case(review_status="approved", reviewer="test reviewer", reviewed_at="2026-11-29"))

    def test_invalid_source_identity_and_duplicate_evidence_fail(self):
        for overrides in ({"product_id": True}, {"clause_name": "../other.pdf"},
                          {"source_sha256": "unknown"}, {"evidence": []}):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                validate_case(case(**overrides))
        value = case()
        value["evidence"][1]["id"] = "e1"
        with self.assertRaisesRegex(ValueError, "evidence|证据"):
            validate_case(value)

    def test_duplicate_case_ids_fail_instead_of_changing_denominators(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            path.write_text((json.dumps(case()) + "\n") * 2, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate|重复"):
                load_cases(path, allow_pending=True)

    def test_source_audit_detects_changed_pdf(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "example.pdf").write_bytes(b"original PDF bytes")
            digest = hashlib.sha256(b"original PDF bytes").hexdigest()
            value = case(source_sha256=digest)
            self.assertEqual(audit_sources([value], root)["issue_count"], 0)
            (root / "example.pdf").write_bytes(b"changed PDF bytes")
            report = audit_sources([value], root)
            self.assertEqual(report["issues"][0]["issue"], "source_missing_or_hash_mismatch")


class ScoringTests(unittest.TestCase):
    def test_ranked_hits_recall_and_mrr_use_independent_evidence_units(self):
        results = [row(retrieved=[
            chunk("p0", "保险费应按合同约定及时交纳。"),
            chunk("p1", "本合同生效之日起 九十日内为等待期。"),
            chunk("p2", "因意外伤害导致的保险事故不受等待期限制。"),
        ])]
        report = build_report([case()], results, modes=["dense"], cutoffs=[1, 2, 3])
        metrics = report["modes"]["dense"]["metrics"]
        self.assertEqual(metrics["hit_rate@1"], 0.0)
        self.assertEqual(metrics["hit_rate@2"], 1.0)
        self.assertEqual(metrics["evidence_recall@2"], 0.5)
        self.assertEqual(metrics["evidence_recall@3"], 1.0)
        self.assertEqual(metrics["mrr@3"], 0.5)
        self.assertEqual(report["label_status"], "provisional")

    def test_same_quote_from_another_product_or_source_is_not_a_hit(self):
        text = case()["evidence"][0]["text"]
        results = [row(retrieved=[chunk("a", text, product_id=2),
                                  chunk("b", text, clause_name="wrong.pdf")])]
        report = build_report([case()], results, modes=["dense"], cutoffs=[3])
        self.assertEqual(report["modes"]["dense"]["metrics"]["hit_rate@3"], 0.0)
        self.assertEqual(report["modes"]["dense"]["scope_violation_count"], 2)

    def test_duplicate_chunks_do_not_shift_retrieval_rank(self):
        irrelevant = chunk("p0", "保险费应按合同约定及时交纳。")
        relevant = chunk("p1", case()["evidence"][0]["text"])
        report = build_report([case()], [row(retrieved=[irrelevant, irrelevant, relevant])],
                              modes=["dense"], cutoffs=[2])
        self.assertEqual(report["modes"]["dense"]["metrics"]["mrr@2"], 0.5)

    def test_errors_and_missing_results_remain_in_the_denominator(self):
        report = build_report([case(), case("case-2"), case("case-3")],
                              [row(retrieved=[chunk("p1", case()["evidence"][0]["text"])]),
                               row("case-2", error="TimeoutError", latency_ms=100)],
                              modes=["dense"], cutoffs=[3])
        summary = report["modes"]["dense"]
        self.assertEqual(summary["case_count"], 3)
        self.assertEqual(summary["error_count"], 1)
        self.assertEqual(summary["missing_count"], 1)
        self.assertAlmostEqual(summary["metrics"]["hit_rate@3"], 1 / 3)
        self.assertEqual(summary["latency_ms"]["p50"], 55.0)
        self.assertEqual(summary["latency_ms"]["p95"], 95.5)

    def test_duplicate_unknown_and_nonfinite_records_are_rejected(self):
        for rows in ([row(), row()], [row("unknown")], [row(latency_ms=float("nan"))],
                     [row(error="failed", retrieved=[chunk("p", "text")])]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                build_report([case()], rows, modes=["dense"], cutoffs=[3])

    def test_financial_punctuation_is_not_discarded_when_matching_evidence(self):
        value = case(evidence=[{"id": "e1", "text": "本项责任的每次免赔金额为1.5万元。", "page": 4}])
        report = build_report([value], [row(retrieved=[chunk("p", "本项责任的每次免赔金额为15万元。")])],
                              modes=["dense"], cutoffs=[1])
        self.assertEqual(report["modes"]["dense"]["metrics"]["hit_rate@1"], 0.0)

    def test_markdown_report_explains_provisional_labels_and_measurement_scope(self):
        report = build_report([case()], [row()], modes=["dense"], cutoffs=[3])
        markdown = render_markdown(report)
        self.assertIn("待复核", markdown)
        self.assertIn("evidence_recall@3", markdown)
        self.assertIn("回答正确率", markdown)


class RunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_mode_failures_are_recorded_and_other_modes_continue(self):
        class Retriever:
            async def retrieve(self, query, k, product_id, *, mode, fetch_k):
                if mode == "bm25":
                    raise RuntimeError("credential text must never be copied into report")
                return [type("Parent", (), {"id": "p", "content": "evidence",
                        "product_id": 1, "clause_name": "example.pdf", "section_path": []})()]
        rows = await run_benchmark([case()], Retriever(), modes=["dense", "bm25"],
                                   k=3, fetch_k=10, timeout=1)
        by_mode = {item["mode"]: item for item in rows}
        self.assertEqual(by_mode["dense"]["retrieved"][0]["id"], "p")
        self.assertEqual(by_mode["bm25"]["error"], "RuntimeError")
        self.assertNotIn("credential text", json.dumps(rows))

    async def test_timeout_is_a_failed_case_and_does_not_hang_the_run(self):
        class Retriever:
            async def retrieve(self, *args, **kwargs):
                await asyncio.Event().wait()
        rows = await run_benchmark([case()], Retriever(), modes=["dense"],
                                   k=3, fetch_k=10, timeout=0.01)
        self.assertEqual(rows[0]["error"], "TimeoutError")
        self.assertEqual(rows[0]["retrieved"], [])

    async def test_cancellation_propagates_instead_of_becoming_a_benchmark_score(self):
        class Retriever:
            async def retrieve(self, *args, **kwargs):
                raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await run_benchmark([case()], Retriever(), modes=["dense"],
                                k=3, fetch_k=10, timeout=1)


class CommandLineTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_rag.py"

    def invoke(self, root, *arguments):
        return subprocess.run([sys.executable, "-B", str(self.script), *map(str, arguments)],
                              cwd=root, capture_output=True, encoding="utf-8",
                              errors="replace", timeout=15)

    def write_inputs(self, root):
        path = root / "cases.jsonl"
        path.write_text(json.dumps(case(), ensure_ascii=False) + "\n", encoding="utf-8")
        bundle = {"schema_version": 1, "dataset_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                  "configuration": {"modes": ["dense"], "k": 3, "fetch_k": 10},
                  "records": [row(retrieved=[chunk("p1", case()["evidence"][0]["text"])])]}
        results = root / "results.json"
        results.write_text(json.dumps(bundle), encoding="utf-8")
        return path, results

    def write_journal_inputs(self, root, content, *, status="interrupted", two_cases=False):
        path, results = self.write_inputs(root)
        if two_cases:
            path.write_text(
                "".join(json.dumps(item, ensure_ascii=False) + "\n"
                        for item in (case(), case("case-2"))),
                encoding="utf-8",
            )
        bundle = json.loads(results.read_text(encoding="utf-8"))
        bundle.update(status=status, dataset_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        if status != "completed":
            bundle["records"] = []
        results.write_text(json.dumps(bundle), encoding="utf-8")
        journal = root / "records.jsonl"
        journal.write_bytes(content)
        return path, results, journal

    def score_journal(self, root, path, results):
        return self.invoke(root, "score", "--dataset", path, "--results", results,
                           "--out", root / "report", "--allow-pending", "--cutoffs", 1, 3)

    def test_incomplete_json_tail_recovers_complete_prefix_for_active_run_states(self):
        record = row(retrieved=[chunk("p1", case()["evidence"][0]["text"])])
        prefix = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        tail = b'{"case_id":'
        for status in ("running", "failed", "interrupted"):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path, results, journal = self.write_journal_inputs(
                    root, prefix + tail, status=status, two_cases=True,
                )
                original_run = results.read_bytes()
                result = self.score_journal(root, path, results)
                self.assertEqual(result.returncode, 1, result.stderr)
                report = json.loads((root / "report/report.json").read_text(encoding="utf-8"))
                self.assertEqual(report["modes"]["dense"]["missing_count"], 1)
                self.assertEqual(report["modes"]["dense"]["metrics"]["hit_rate@1"], 0.5)
                self.assertEqual(report["provenance"]["discarded_tail_bytes"], len(tail))
                self.assertEqual(report["provenance"]["journal_recovery"], {
                    "source": "records.jsonl", "records_loaded": 1,
                    "discarded_incomplete_tail": True,
                })
                self.assertEqual(results.read_bytes(), original_run)
                self.assertEqual(journal.read_bytes(), prefix + tail)

    def test_incomplete_utf8_tail_recovers_complete_prefix(self):
        record = row(retrieved=[chunk("p1", case()["evidence"][0]["text"])])
        prefix = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
        tail = '{"case_id":"评'.encode("utf-8")[:-1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, results, _ = self.write_journal_inputs(root, prefix + tail)
            result = self.score_journal(root, path, results)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((root / "report/report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["modes"]["dense"]["metrics"]["hit_rate@1"], 1.0)
            self.assertEqual(report["provenance"]["discarded_tail_bytes"], len(tail))
            self.assertTrue(report["provenance"]["journal_recovery"]["discarded_incomplete_tail"])

    def test_valid_final_json_without_newline_is_loaded_and_not_discarded(self):
        record = row(retrieved=[chunk("p1", case()["evidence"][0]["text"])])
        content = json.dumps(record, ensure_ascii=False).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, results, _ = self.write_journal_inputs(root, content)
            result = self.score_journal(root, path, results)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((root / "report/report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["modes"]["dense"]["metrics"]["hit_rate@1"], 1.0)
            self.assertEqual(report["provenance"]["discarded_tail_bytes"], 0)
            self.assertEqual(report["provenance"]["journal_recovery"]["records_loaded"], 1)
            self.assertFalse(report["provenance"]["journal_recovery"]["discarded_incomplete_tail"])

    def test_complete_or_middle_malformed_json_lines_still_fail(self):
        valid = (json.dumps(row()) + "\n").encode("utf-8")
        for content in (valid + b'{"case_id":\n', b'{"case_id":\n' + valid):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path, results, _ = self.write_journal_inputs(root, content)
                result = self.score_journal(root, path, results)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse((root / "report").exists())

    def test_complete_or_middle_invalid_utf8_lines_still_fail(self):
        valid = (json.dumps(row()) + "\n").encode("utf-8")
        invalid = '{"case_id":"评'.encode("utf-8")[:-1] + b'\n'
        for content in (valid + invalid, invalid + valid):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path, results, _ = self.write_journal_inputs(root, content)
                result = self.score_journal(root, path, results)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse((root / "report").exists())

    def test_duplicate_journal_case_mode_is_not_hidden_by_unterminated_last_line(self):
        valid = json.dumps(row()).encode("utf-8")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, results, _ = self.write_journal_inputs(root, valid + b'\n' + valid)
            result = self.score_journal(root, path, results)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("duplicate", result.stderr)
            self.assertFalse((root / "report").exists())

    def test_completed_bundle_does_not_read_or_recover_its_journal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, results, _ = self.write_journal_inputs(root, b'{"case_id":', status="completed")
            result = self.score_journal(root, path, results)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((root / "report/report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["modes"]["dense"]["metrics"]["hit_rate@1"], 1.0)
            self.assertNotIn("journal_recovery", report["provenance"])

    def test_validate_runs_from_another_directory_without_services(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, _ = self.write_inputs(root)
            result = self.invoke(root, "validate", "--dataset", path)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["review_status"], {"pending": 1})

    def test_live_run_refuses_pending_labels_before_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, _ = self.write_inputs(root)
            output = root / "report"
            result = self.invoke(root, "run", "--dataset", path, "--out", output)
            self.assertEqual(result.returncode, 2)
            self.assertIn("pending", result.stderr)
            self.assertFalse(output.exists())

    def test_score_writes_reproducible_provisional_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, results = self.write_inputs(root)
            output = root / "report"
            result = self.invoke(root, "score", "--dataset", path, "--results", results,
                                 "--out", output, "--allow-pending", "--cutoffs", 1, 3)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["modes"]["dense"]["metrics"]["hit_rate@1"], 1.0)
            self.assertEqual(report["label_status"], "provisional")
            self.assertTrue((output / "report.md").is_file())

    def test_score_rejects_dataset_drift_and_never_overwrites_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, results = self.write_inputs(root)
            output = root / "report"
            output.mkdir()
            sentinel = output / "report.json"
            sentinel.write_text("keep", encoding="utf-8")
            result = self.invoke(root, "score", "--dataset", path, "--results", results,
                                 "--out", output, "--allow-pending", "--cutoffs", 1, 3)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
            path.write_text(path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
            result = self.invoke(root, "score", "--dataset", path, "--results", results,
                                 "--out", root / "new-report", "--allow-pending", "--cutoffs", 1, 3)
            self.assertEqual(result.returncode, 2)
            self.assertIn("SHA-256", result.stderr)


if __name__ == "__main__":
    unittest.main()
