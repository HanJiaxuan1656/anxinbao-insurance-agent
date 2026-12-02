import unittest
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from app.evaluation.agent_benchmark import (
    build_agent_report,
    render_agent_markdown,
    run_scenario_tests,
    validate_scenarios,
)


class AgentEvaluationTests(unittest.TestCase):
    def test_scenario_validation_rejects_duplicate_scenario_ids(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            validate_scenarios([
                {"id": "same", "title": "one", "category": "plan", "test_ids": ["test.sample"]},
                {"id": "same", "title": "two", "category": "handoff", "test_ids": ["test.other"]},
            ])

    def test_scenario_validation_rejects_duplicate_test_ids(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            validate_scenarios([
                {"id": "one", "title": "one", "category": "plan",
                 "test_ids": ["test.sample", "test.sample"]},
            ])

    def test_runner_records_each_test_status_without_exposing_failure_text(self):
        class ResultTest(unittest.TestCase):
            def __init__(self, test_id, behavior):
                super().__init__("runTest")
                self.test_id = test_id
                self.behavior = behavior

            def id(self):
                return self.test_id

            def runTest(self):
                if self.behavior == "fail":
                    self.fail("sample failure")
                if self.behavior == "skip":
                    self.skipTest("skipped sample")
                if self.behavior == "subtest_fail":
                    with self.subTest("failure"):
                        self.fail("subtest failure")

        class Loader:
            def loadTestsFromName(self, test_id):
                behavior = next((name for name in ("subtest_fail", "skip", "fail")
                                 if test_id.endswith(name)), "pass")
                return unittest.TestSuite([ResultTest(test_id, behavior)])

        scenarios = [{
            "id": "sample",
            "title": "sample",
            "category": "smoke",
            "test_ids": [
                "test.sample.pass",
                "test.sample.fail",
                "test.sample.skip",
                "test.sample.subtest_fail",
            ],
        }]
        results = run_scenario_tests(scenarios, loader=Loader())
        records = results[0]["tests"]
        self.assertEqual([record["status"] for record in records],
                         ["passed", "failed", "skipped", "failed"])
        self.assertEqual(records[1]["failure_type"], "AssertionError")
        self.assertEqual(records[3]["failure_type"], "AssertionError")
        self.assertNotIn("sample failure", str(results))
        self.assertNotIn("subtest failure", str(results))
        self.assertGreaterEqual(records[0]["latency_ms"], 0)

    def test_report_calculates_scenario_test_citation_and_side_effect_rates(self):
        scenarios = [
            {"id": "plan", "title": "plan", "category": "plan",
             "checks": ["citations", "side_effects"], "test_ids": ["test.plan"]},
            {"id": "handoff", "title": "handoff", "category": "handoff",
             "checks": ["side_effects"], "test_ids": ["test.handoff"]},
        ]
        results = [
            {"scenario_id": "plan", "status": "passed", "latency_ms": 20,
             "tests": [{"test_id": "test.plan", "status": "passed", "failure_type": None, "latency_ms": 20}]},
            {"scenario_id": "handoff", "status": "failed", "latency_ms": 40,
             "tests": [{"test_id": "test.handoff", "status": "failed", "failure_type": "AssertionError", "latency_ms": 40}]},
        ]

        report = build_agent_report(scenarios, results)

        self.assertEqual(report["summary"]["scenario_pass_rate"], 0.5)
        self.assertEqual(report["summary"]["test_pass_rate"], 0.5)
        self.assertEqual(report["summary"]["citation_scenario_pass_rate"], 1.0)
        self.assertEqual(report["summary"]["side_effect_scenario_pass_rate"], 0.5)
        self.assertEqual(report["failure_types"], {"AssertionError": 1})
        self.assertEqual(report["latency_ms"]["p50"], 30)

    def test_markdown_report_states_what_offline_pass_does_not_prove(self):
        scenarios = [{"id": "plan", "title": "plan", "category": "plan",
                      "checks": ["citations"], "test_ids": ["test.plan"]}]
        results = [{"scenario_id": "plan", "status": "passed", "latency_ms": 12,
                    "tests": [{"test_id": "test.plan", "status": "passed",
                                "failure_type": None, "latency_ms": 12}]}]
        markdown = render_agent_markdown(build_agent_report(scenarios, results))
        self.assertIn("deterministic workflow regression", markdown)
        self.assertIn("真实模型回答准确率", markdown)

    def test_report_requires_every_expected_test_and_consistent_scenario_status(self):
        scenarios = [{"id": "plan", "title": "plan", "category": "plan",
                      "checks": [], "test_ids": ["test.one", "test.two"]}]
        incomplete = [{"scenario_id": "plan", "status": "passed", "latency_ms": 12,
                       "tests": [{"test_id": "test.one", "status": "passed",
                                   "failure_type": None, "latency_ms": 12}]}]
        with self.assertRaisesRegex(ValueError, "test_ids"):
            build_agent_report(scenarios, incomplete)

        inconsistent = [{"scenario_id": "plan", "status": "passed", "latency_ms": 12,
                         "tests": [
                             {"test_id": "test.one", "status": "failed",
                              "failure_type": "AssertionError", "latency_ms": 6},
                             {"test_id": "test.two", "status": "passed",
                              "failure_type": None, "latency_ms": 6},
                         ]}]
        with self.assertRaisesRegex(ValueError, "status"):
            build_agent_report(scenarios, inconsistent)

    def test_missing_scenario_tests_stay_in_the_test_rate_denominator(self):
        scenarios = [
            {"id": "one", "title": "one", "category": "unit",
             "checks": [], "test_ids": ["test.one"]},
            {"id": "two", "title": "two", "category": "unit",
             "checks": [], "test_ids": ["test.two", "test.three"]},
        ]
        result = {"scenario_id": "one", "status": "passed", "latency_ms": 10,
                  "tests": [{"test_id": "test.one", "status": "passed",
                              "failure_type": None, "latency_ms": 10}]}

        report = build_agent_report(scenarios, [result])

        self.assertEqual(report["summary"]["test_count"], 3)
        self.assertEqual(report["summary"]["test_missing_count"], 2)
        self.assertAlmostEqual(report["summary"]["test_pass_rate"], 1 / 3)


class AgentEvaluationCliTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / "scripts" / "evaluate_agent.py"

    def test_score_rejects_partial_or_tampered_run_without_creating_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = root / "scenarios.json"
            dataset.write_text(json.dumps({
                "schema_version": 1,
                "evaluation_kind": "deterministic_workflow_regression",
                "scenarios": [{"id": "one", "title": "one",
                                 "category": "unit", "test_ids": ["test.one"]}],
            }), encoding="utf-8")
            digest = hashlib.sha256(dataset.read_bytes()).hexdigest()
            base = {"schema_version": 1, "benchmark_type": "deterministic_workflow_regression",
                    "dataset_sha256": digest}
            bundles = [
                {**base, "status": "interrupted", "results": []},
                {**base, "status": "completed", "results": [
                    {"scenario_id": "one", "status": "passed", "latency_ms": 1, "tests": []}
                ]},
            ]
            for index, bundle in enumerate(bundles):
                with self.subTest(index=index):
                    results = root / f"run-{index}.json"
                    output = root / f"report-{index}"
                    results.write_text(json.dumps(bundle), encoding="utf-8")
                    process = subprocess.run(
                        [sys.executable, "-B", str(self.script), "score",
                         "--dataset", str(dataset), "--results", str(results), "--out", str(output)],
                        capture_output=True, encoding="utf-8", errors="replace", timeout=15,
                    )
                    self.assertEqual(process.returncode, 2, process.stderr)
                    self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
