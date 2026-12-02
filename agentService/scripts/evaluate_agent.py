"""Run or rescore deterministic, offline Agent workflow regressions."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEST_ROOT = PROJECT_ROOT / "tests"
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(TEST_ROOT))

from app.evaluation.agent_benchmark import (
    build_agent_report,
    render_agent_markdown,
    resolve_scenario_tests,
    run_scenario_tests,
    validate_scenarios,
)

DEFAULT_DATASET = PROJECT_ROOT / "data/evaluation/agent_workflows.seed.json"


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("validate", "run", "score"):
        sub = commands.add_parser(command)
        sub.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
        if command != "validate":
            sub.add_argument("--out", type=Path, required=True, help="new output directory; never overwritten")
        if command == "score":
            sub.add_argument("--results", type=Path, required=True, help="run.json from a previous run")
    return parser


def _load_dataset(path: Path) -> tuple[list[dict], str]:
    raw = path.read_bytes()
    payload = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise ValueError("dataset must be a schema_version=1 JSON object")
    if payload.get("evaluation_kind") != "deterministic_workflow_regression":
        raise ValueError("dataset has an unsupported evaluation_kind")
    return validate_scenarios(payload.get("scenarios")), hashlib.sha256(raw).hexdigest()


def _write_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _save_report(output: Path, report: dict) -> int:
    _write_json(output / "report.json", report)
    (output / "report.md").write_text(render_agent_markdown(report), encoding="utf-8")
    summary = report["summary"]
    print(json.dumps({
        "report": str((output / "report.md").resolve()),
        "scenario_pass_count": summary["scenario_pass_count"],
        "scenario_count": summary["scenario_count"],
        "test_pass_count": summary["test_pass_count"],
        "test_count": summary["test_count"],
    }, ensure_ascii=False))
    return 0 if summary["scenario_pass_count"] == summary["scenario_count"] else 1


def _run(args: argparse.Namespace, scenarios: list[dict], digest: str) -> int:
    resolve_scenario_tests(scenarios)
    args.out.mkdir(parents=True, exist_ok=False)
    bundle = {
        "schema_version": 1,
        "benchmark_type": "deterministic_workflow_regression",
        "status": "running",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "dataset_sha256": digest,
        "scenario_ids": [scenario["id"] for scenario in scenarios],
        "external_service_calls": False,
        "results": [],
    }
    _write_json(args.out / "run.json", bundle)
    try:
        bundle["results"] = run_scenario_tests(scenarios)
        bundle["status"] = "completed"
    except BaseException as error:
        bundle["status"] = "interrupted" if isinstance(error, KeyboardInterrupt) else "failed"
        bundle["failure_type"] = type(error).__name__
        _write_json(args.out / "run.json", bundle)
        raise
    _write_json(args.out / "run.json", bundle)
    report = build_agent_report(scenarios, bundle["results"], dataset_sha256=digest)
    return _save_report(args.out, report)


def _score(args: argparse.Namespace, scenarios: list[dict], digest: str) -> int:
    bundle = json.loads(args.results.read_text(encoding="utf-8-sig"))
    if (not isinstance(bundle, dict) or bundle.get("schema_version") != 1
            or bundle.get("benchmark_type") != "deterministic_workflow_regression"):
        raise ValueError("results must be a deterministic workflow regression run bundle")
    if bundle.get("dataset_sha256") != digest:
        raise ValueError("dataset SHA-256 differs from the recorded run")
    if bundle.get("status") != "completed":
        raise ValueError("only completed runs can be rescored")
    if not isinstance(bundle.get("results"), list):
        raise ValueError("results bundle must include a results list")
    report = build_agent_report(scenarios, bundle["results"], dataset_sha256=digest)
    args.out.mkdir(parents=True, exist_ok=False)
    return _save_report(args.out, report)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        scenarios, digest = _load_dataset(args.dataset)
        if args.command == "validate":
            resolve_scenario_tests(scenarios)
            print(json.dumps({
                "dataset_sha256": digest,
                "scenario_count": len(scenarios),
                "test_count": sum(len(scenario["test_ids"]) for scenario in scenarios),
                "external_service_calls": False,
            }, ensure_ascii=False, indent=2))
            return 0
        if args.command == "run":
            return _run(args, scenarios, digest)
        return _score(args, scenarios, digest)
    except (ValueError, OSError, json.JSONDecodeError) as error:
        parser.exit(2, f"evaluation failed ({type(error).__name__}): {error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "evaluation interrupted; partial run metadata was retained\n")
    except Exception as error:
        parser.exit(2, f"evaluation failed ({type(error).__name__}); inspect local test output\n")


if __name__ == "__main__":
    raise SystemExit(main())
