"""Score deterministic, offline Agent workflow regression scenarios."""

from __future__ import annotations

import io
import math
import time
import unittest
from collections import Counter, defaultdict
from contextlib import redirect_stderr, redirect_stdout


_SUPPORTED_CHECKS = {"citations", "side_effects", "confirmation", "authorization", "handoff"}
_SCENARIO_STATUSES = {"passed", "failed", "incomplete", "missing"}


def validate_scenarios(scenarios: object) -> list[dict]:
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError("scenarios must be a non-empty list")

    validated, scenario_ids, test_ids = [], set(), set()
    for index, scenario in enumerate(scenarios, 1):
        if not isinstance(scenario, dict):
            raise ValueError(f"scenario {index} must be an object")
        for field in ("id", "title", "category"):
            value = scenario.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"scenario {index}.{field} must be a non-empty string")
        if scenario["id"] in scenario_ids:
            raise ValueError(f"duplicate scenario id: {scenario['id']}")
        scenario_ids.add(scenario["id"])

        tests = scenario.get("test_ids")
        if not isinstance(tests, list) or not tests or any(
            not isinstance(test_id, str) or not test_id.strip() for test_id in tests
        ):
            raise ValueError(f"scenario {scenario['id']}.test_ids must be a non-empty list")
        for test_id in tests:
            if test_id in test_ids:
                raise ValueError(f"duplicate test id: {test_id}")
            test_ids.add(test_id)

        checks = scenario.get("checks", [])
        if (not isinstance(checks, list) or any(not isinstance(check, str) for check in checks)
                or len(checks) != len(set(checks))
                or any(check not in _SUPPORTED_CHECKS for check in checks)):
            raise ValueError(f"scenario {scenario['id']}.checks contains an unsupported check")
        expectations = scenario.get("expectations", [])
        if not isinstance(expectations, list) or any(
            not isinstance(item, str) or not item.strip() for item in expectations
        ):
            raise ValueError(f"scenario {scenario['id']}.expectations must be a list of strings")
        validated.append({**scenario, "test_ids": list(tests), "checks": list(checks),
                          "expectations": list(expectations)})
    return validated


def resolve_scenario_tests(scenarios: list[dict]) -> None:
    scenarios = validate_scenarios(scenarios)
    loader = unittest.defaultTestLoader
    for scenario in scenarios:
        for test_id in scenario["test_ids"]:
            suite = loader.loadTestsFromName(test_id)
            if loader.errors or suite.countTestCases() != 1:
                loader.errors.clear()
                raise ValueError(f"scenario test cannot be resolved: {test_id}")


def run_scenario_tests(scenarios: list[dict], *, loader=None) -> list[dict]:
    scenarios = validate_scenarios(scenarios)
    loader = loader or unittest.defaultTestLoader
    results = []

    for scenario in scenarios:
        suite = unittest.TestSuite()
        for test_id in scenario["test_ids"]:
            test_suite = loader.loadTestsFromName(test_id)
            if getattr(loader, "errors", []) or test_suite.countTestCases() != 1:
                if hasattr(loader, "errors"):
                    loader.errors.clear()
                raise ValueError(f"scenario test cannot be resolved: {test_id}")
            suite.addTests(test_suite)

        class TimedResult(unittest.TestResult):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.started: dict[str, float] = {}
                self.elapsed: dict[str, float] = {}
                self.failure_types: dict[str, str] = {}
                self.test_status: dict[str, str] = {}

            def startTest(self, test):
                self.started[test.id()] = time.perf_counter()
                self.test_status[test.id()] = "passed"
                super().startTest(test)

            def stopTest(self, test):
                started = self.started.pop(test.id(), time.perf_counter())
                self.elapsed[test.id()] = (time.perf_counter() - started) * 1000
                super().stopTest(test)

            def addFailure(self, test, err):
                self.failure_types[test.id()] = err[0].__name__
                self.test_status[test.id()] = "failed"
                super().addFailure(test, err)

            def addError(self, test, err):
                self.failure_types[test.id()] = err[0].__name__
                self.test_status[test.id()] = "failed"
                super().addError(test, err)

            def addSkip(self, test, reason):
                self.test_status[test.id()] = "skipped"
                super().addSkip(test, reason)

            def addSubTest(self, test, subtest, err):
                if err is not None:
                    self.failure_types[test.id()] = err[0].__name__
                    self.test_status[test.id()] = "failed"
                super().addSubTest(test, subtest, err)

        output = io.StringIO()
        started = time.perf_counter()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = unittest.TextTestRunner(
                stream=output, verbosity=0, resultclass=TimedResult
            ).run(suite)
        failure_types = result.failure_types
        test_results = [
            {
                "test_id": test_id,
                "status": result.test_status.get(test_id, "missing"),
                "failure_type": failure_types.get(test_id),
                "latency_ms": round(result.elapsed.get(test_id, 0.0), 3),
            }
            for test_id in scenario["test_ids"]
        ]
        statuses = [item["status"] for item in test_results]
        if "failed" in statuses:
            scenario_status = "failed"
        elif "skipped" in statuses:
            scenario_status = "incomplete"
        elif "missing" in statuses:
            scenario_status = "missing"
        else:
            scenario_status = "passed"
        results.append({
            "scenario_id": scenario["id"],
            "status": scenario_status,
            "latency_ms": round((time.perf_counter() - started) * 1000, 3),
            "tests": test_results,
        })
    return results


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low, high = math.floor(position), math.ceil(position)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (position - low), 3)


def build_agent_report(scenarios: list[dict], results: list[dict], *, dataset_sha256: str | None = None) -> dict:
    scenarios = validate_scenarios(scenarios) if scenarios else []
    by_id = {scenario["id"]: scenario for scenario in scenarios}
    recorded = {}
    for result in results:
        if not isinstance(result, dict) or result.get("scenario_id") not in by_id:
            raise ValueError("result references an unknown scenario")
        scenario_id = result["scenario_id"]
        if scenario_id in recorded:
            raise ValueError(f"duplicate scenario result: {scenario_id}")
        if result.get("status") not in _SCENARIO_STATUSES - {"missing"}:
            raise ValueError(f"invalid result status for scenario {scenario_id}")
        if not isinstance(result.get("tests"), list):
            raise ValueError(f"scenario {scenario_id}.tests must be a list")
        recorded[scenario_id] = result

    scenario_rows = []
    category_rows = defaultdict(list)
    test_statuses, latencies = [], []
    failure_types = Counter()
    for scenario in scenarios:
        result = recorded.get(scenario["id"])
        expected_test_ids = scenario["test_ids"]
        raw_tests = result["tests"] if result else []
        tests_by_id = {}
        for test in raw_tests:
            if not isinstance(test, dict):
                raise ValueError(f"test result in scenario {scenario['id']} must be an object")
            test_id = test.get("test_id")
            if not isinstance(test_id, str) or test_id not in expected_test_ids:
                raise ValueError(f"unknown test id in scenario {scenario['id']}")
            if test_id in tests_by_id:
                raise ValueError(f"duplicate test id in scenario {scenario['id']}: {test_id}")
            if test.get("status") not in {"passed", "failed", "skipped", "missing"}:
                raise ValueError(f"invalid test status in scenario {scenario['id']}")
            failure_type = test.get("failure_type")
            if failure_type is not None and not isinstance(failure_type, str):
                raise ValueError(f"invalid failure_type in scenario {scenario['id']}")
            latency_ms = test.get("latency_ms")
            if (isinstance(latency_ms, bool) or not isinstance(latency_ms, (int, float))
                    or not math.isfinite(latency_ms) or latency_ms < 0):
                raise ValueError(f"invalid test latency in scenario {scenario['id']}")
            tests_by_id[test_id] = test
        if result and set(tests_by_id) != set(expected_test_ids):
            raise ValueError(f"scenario {scenario['id']}.test_ids do not match the scenario catalog")
        tests = [
            tests_by_id.get(test_id, {"test_id": test_id, "status": "missing",
                                      "failure_type": None, "latency_ms": None})
            for test_id in expected_test_ids
        ]
        test_statuses_for_scenario = [test["status"] for test in tests]
        if "failed" in test_statuses_for_scenario:
            computed_status = "failed"
        elif "skipped" in test_statuses_for_scenario:
            computed_status = "incomplete"
        elif "missing" in test_statuses_for_scenario:
            computed_status = "missing"
        else:
            computed_status = "passed"
        if result and result["status"] != computed_status:
            raise ValueError(f"scenario {scenario['id']} status does not match test results")
        status = computed_status
        if result:
            latency = result.get("latency_ms")
            if isinstance(latency, (int, float)) and not isinstance(latency, bool) and math.isfinite(latency) and latency >= 0:
                latencies.append(float(latency))
        for test in tests:
            test_status = test.get("status")
            test_statuses.append(test_status)
            if test.get("failure_type"):
                failure_types[test["failure_type"]] += 1
        row = {"scenario_id": scenario["id"], "title": scenario["title"],
               "category": scenario["category"], "checks": scenario["checks"],
               "expectations": scenario["expectations"], "status": status,
               "test_count": len(expected_test_ids),
               "test_pass_count": sum(test.get("status") == "passed" for test in tests),
               "latency_ms": result.get("latency_ms") if result else None,
               "tests": tests}
        scenario_rows.append(row)
        category_rows[scenario["category"]].append(row)

    scenario_count = len(scenarios)
    test_count = len(test_statuses)
    citation_rows = [row for row in scenario_rows if "citations" in row["checks"]]
    side_effect_rows = [row for row in scenario_rows if "side_effects" in row["checks"]]
    passed_scenarios = sum(row["status"] == "passed" for row in scenario_rows)
    passed_tests = sum(status == "passed" for status in test_statuses)
    summary = {
        "scenario_count": scenario_count,
        "scenario_pass_count": passed_scenarios,
        "scenario_fail_count": sum(row["status"] == "failed" for row in scenario_rows),
        "scenario_incomplete_count": sum(row["status"] == "incomplete" for row in scenario_rows),
        "scenario_missing_count": sum(row["status"] == "missing" for row in scenario_rows),
        "scenario_pass_rate": passed_scenarios / scenario_count if scenario_count else None,
        "test_count": test_count,
        "test_pass_count": passed_tests,
        "test_fail_count": sum(status == "failed" for status in test_statuses),
        "test_skipped_count": sum(status == "skipped" for status in test_statuses),
        "test_missing_count": sum(status == "missing" for status in test_statuses),
        "test_pass_rate": passed_tests / test_count if test_count else None,
        "citation_scenario_count": len(citation_rows),
        "citation_scenario_pass_count": sum(row["status"] == "passed" for row in citation_rows),
        "citation_scenario_pass_rate": (sum(row["status"] == "passed" for row in citation_rows) / len(citation_rows)
                                            if citation_rows else None),
        "side_effect_scenario_count": len(side_effect_rows),
        "side_effect_scenario_pass_count": sum(row["status"] == "passed" for row in side_effect_rows),
        "side_effect_scenario_pass_rate": (sum(row["status"] == "passed" for row in side_effect_rows) / len(side_effect_rows)
                                              if side_effect_rows else None),
    }
    categories = {}
    for category, rows in sorted(category_rows.items()):
        count = len(rows)
        categories[category] = {
            "scenario_count": count,
            "scenario_pass_count": sum(row["status"] == "passed" for row in rows),
            "scenario_pass_rate": sum(row["status"] == "passed" for row in rows) / count,
        }
    return {
        "schema_version": 1,
        "benchmark_type": "deterministic_workflow_regression",
        "external_service_calls": False,
        "dataset_sha256": dataset_sha256,
        "summary": summary,
        "categories": categories,
        "latency_ms": {"sample_count": len(latencies), "p50": _percentile(latencies, 0.5),
                         "p95": _percentile(latencies, 0.95)},
        "failure_types": dict(sorted(failure_types.items())),
        "scenarios": scenario_rows,
        "limitations": [
            "This report measures deterministic workflow wiring and assertions using test doubles.",
            "It does not prove real-model answer accuracy, production task success, or token cost.",
            "Latency reflects local regression execution and is not production service latency.",
        ],
    }


def render_agent_markdown(report: dict) -> str:
    summary = report["summary"]
    scenario_rate = "—" if summary["scenario_pass_rate"] is None else f"{summary['scenario_pass_rate']:.1%}"
    test_rate = "—" if summary["test_pass_rate"] is None else f"{summary['test_pass_rate']:.1%}"
    citation_rate = "—" if summary["citation_scenario_pass_rate"] is None else f"{summary['citation_scenario_pass_rate']:.1%}"
    side_effect_rate = "—" if summary["side_effect_scenario_pass_rate"] is None else f"{summary['side_effect_scenario_pass_rate']:.1%}"
    latency = report["latency_ms"]
    p50 = "—" if latency["p50"] is None else f"{latency['p50']:.2f}"
    p95 = "—" if latency["p95"] is None else f"{latency['p95']:.2f}"
    lines = [
        "# Agent 工作流离线回归报告", "",
        "本报告是 deterministic workflow regression（确定性工作流回归），使用固定测试替身和内存依赖。", "",
        f"- 场景通过率：{summary['scenario_pass_count']}/{summary['scenario_count']}（{scenario_rate}）",
        f"- 断言通过率：{summary['test_pass_count']}/{summary['test_count']}（{test_rate}）",
        f"- 引用场景通过率：{summary['citation_scenario_pass_count']}/{summary['citation_scenario_count']}（{citation_rate}）",
        f"- 副作用边界场景通过率：{summary['side_effect_scenario_pass_count']}/{summary['side_effect_scenario_count']}（{side_effect_rate}）",
        f"- 场景耗时 p50 / p95：{p50} / {p95} ms（仅本机回归耗时）", "",
        "| 场景 | 类别 | 状态 | 检查项 | 耗时 ms |",
        "| --- | --- | --- | --- | ---: |",
    ]
    for scenario in report["scenarios"]:
        latency_value = "—" if scenario["latency_ms"] is None else f"{scenario['latency_ms']:.2f}"
        check_text = "、".join(scenario["checks"]) or "—"
        lines.append(f"| {scenario['title']} | {scenario['category']} | {scenario['status']} | {check_text} | {latency_value} |")
        for test in scenario["tests"]:
            detail = test["test_id"]
            if test.get("failure_type"):
                detail += f"（{test['failure_type']}）"
            lines.append(f"| ↳ `{detail}` | | {test['status']} | | {test['latency_ms']:.2f} |")
    lines.extend(["", "## 结果边界", "",
                  "- 这组离线评测验证固定流程、工具交互、确认边界、引用保存和权限断言是否符合测试预期。",
                  "- 它不证明真实模型回答准确率、生产任务成功率，也不估算 token 成本。",
                  "- p50 / p95 只反映本机回归执行时间，不代表线上请求延迟。", ""])
    return "\n".join(lines)
