"""Validate, run, and human-score fixed-evidence answer evaluations."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.evaluation.answer_benchmark import (
    build_answer_report,
    build_review_template,
    load_answer_cases,
    render_answer_markdown,
    validate_result_rows,
    validate_review_rows,
)
from app.evaluation.answer_live import SYSTEM_PROMPT
from app.evaluation.dataset import audit_sources


DEFAULT_DATASET = PROJECT_ROOT / "data/evaluation/insurance_answer.seed.jsonl"
MAX_RUN_CASES = 3
PROMPT_VERSION = "fixed-evidence-answer-v1"


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate")
    validate.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    validate.add_argument("--source-root", type=Path, default=PROJECT_ROOT / "data/raw/kb")
    validate.add_argument("--check-sources", action="store_true")
    validate.add_argument("--verify-pdf", action="store_true")

    run = commands.add_parser("run")
    run.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    run.add_argument("--source-root", type=Path, default=PROJECT_ROOT / "data/raw/kb")
    run.add_argument("--out", type=Path, required=True, help="new output directory; never overwritten")
    run.add_argument("--limit", type=int, default=MAX_RUN_CASES, help="1 to 3 cases, to cap live calls")
    run.add_argument("--case-ids", nargs="+", help="explicit approved case IDs; at most 3")
    run.add_argument("--timeout", type=float, default=60.0, help="per-case request timeout in seconds")

    template = commands.add_parser("review-template")
    template.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    template.add_argument("--results", type=Path, required=True, help="completed run.json")
    template.add_argument("--out", type=Path, required=True, help="new directory for reviews.json")

    score = commands.add_parser("score")
    score.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    score.add_argument("--results", type=Path, required=True, help="completed run.json")
    score.add_argument("--reviews", type=Path, required=True, help="reviews.json from review-template")
    score.add_argument("--out", type=Path, required=True, help="new output directory; never overwritten")
    return parser


def _read_dataset(path):
    raw = path.read_bytes()
    cases = load_answer_cases(path)
    return cases, hashlib.sha256(raw).hexdigest()


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _run_bundle(path, cases, digest):
    bundle = _read_json(path)
    if not isinstance(bundle, dict) or bundle.get("schema_version") != 1:
        raise ValueError("results must be a schema_version=1 run bundle")
    if bundle.get("benchmark_type") != "fixed_evidence_answer":
        raise ValueError("results are not a fixed-evidence answer run")
    if bundle.get("dataset_sha256") != digest:
        raise ValueError("dataset SHA-256 differs from the recorded run")
    if bundle.get("status") != "completed":
        raise ValueError("only completed runs can be reviewed or rescored")
    case_ids = bundle.get("case_ids")
    if (not isinstance(case_ids, list) or not case_ids
            or any(not isinstance(item, str) for item in case_ids)
            or len(case_ids) != len(set(case_ids))):
        raise ValueError("run bundle has invalid case_ids")
    index = {item["id"]: item for item in cases}
    if any(case_id not in index for case_id in case_ids):
        raise ValueError("run bundle references a case outside the dataset")
    selected = [index[case_id] for case_id in case_ids]
    results = bundle.get("results")
    validate_result_rows(selected, results)
    if [row["case_id"] for row in results] != case_ids:
        raise ValueError("result order must match run case_ids")
    return bundle, selected


def _validate_source_evidence(cases, source_root):
    audit = audit_sources(cases, source_root, verify_pdf=True)
    if audit["issue_count"]:
        raise ValueError(f"PDF hash/page evidence audit failed for {audit['issue_count']} item(s)")
    return audit


async def _run_live(args, cases, digest, source_audit):
    from contextlib import AsyncExitStack

    from app.core.config import settings
    from app.core.llm import build_chat_model, register_client_cleanup

    args.out.mkdir(parents=True, exist_ok=False)
    run_path = args.out / "run.json"
    live_module = PROJECT_ROOT / "app/evaluation/answer_live.py"
    provider = settings.llm.evaluation_provider
    model_name = (
        settings.llm.ollama_model if provider == "ollama"
        else settings.llm.dashscope_chat_model
    )
    bundle = {
        "schema_version": 1,
        "benchmark_type": "fixed_evidence_answer",
        "status": "running",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "provider": provider,
        "model": model_name,
        "prompt_version": PROMPT_VERSION,
        "prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest(),
        "generator_sha256": hashlib.sha256(live_module.read_bytes()).hexdigest(),
        "dataset_sha256": digest,
        "case_ids": [item["id"] for item in cases],
        "source_audit": source_audit,
        "request_policy": {"max_cases": MAX_RUN_CASES, "retries": 0, "concurrency": 1},
        "external_service_calls": True,
        "results": [],
    }
    _write_json(run_path, bundle)
    try:
        from app.evaluation.answer_live import generate_answers

        async with AsyncExitStack() as resources:
            model = build_chat_model(provider, max_tokens=1200, max_retries=0)
            register_client_cleanup(model, resources)
            bundle["results"] = await generate_answers(
                cases, model, timeout=args.timeout,
                on_result=lambda row: _checkpoint_result(bundle, run_path, row),
            )
        bundle["status"] = "completed"
    except KeyboardInterrupt:
        bundle["status"] = "interrupted"
        bundle["failure_type"] = "KeyboardInterrupt"
        _write_json(run_path, bundle)
        raise
    except Exception as error:
        bundle["status"] = "failed"
        bundle["failure_type"] = type(error).__name__
        _write_json(run_path, bundle)
        raise
    _write_json(run_path, bundle)
    report = build_answer_report(cases, bundle["results"], [])
    report["provenance"] = {key: value for key, value in bundle.items() if key != "results"}
    _write_json(args.out / "report.json", report)
    (args.out / "report.md").write_text(render_answer_markdown(report), encoding="utf-8")
    print(json.dumps({"run": str(run_path.resolve()), "case_count": len(cases),
                      "generation_error_count": report["summary"]["generation_error_count"]}, ensure_ascii=False))
    return 1 if report["summary"]["generation_error_count"] else 0


def _checkpoint_result(bundle, run_path, row):
    bundle["results"].append(row)
    _write_json(run_path, bundle)


def _validate(args, cases, digest):
    audit = None
    if args.check_sources or args.verify_pdf:
        audit = audit_sources(cases, args.source_root, verify_pdf=args.verify_pdf)
    print(json.dumps({
        "dataset_sha256": digest,
        "case_count": len(cases),
        "review_status": {
            "pending": sum(item["review_status"] == "pending" for item in cases),
            "approved": sum(item["review_status"] == "approved" for item in cases),
        },
        "source_document_count": len({item["source_sha256"] for item in cases}),
        "external_service_calls": False,
        "source_audit": audit,
    }, ensure_ascii=False, indent=2))
    return 1 if audit and audit["issue_count"] else 0


def _review_template(args, cases, digest):
    bundle, selected = _run_bundle(args.results, cases, digest)
    result_hash = hashlib.sha256(args.results.read_bytes()).hexdigest()
    reviews = build_review_template(selected, bundle["results"])
    envelope = {
        "schema_version": 1,
        "benchmark_type": "fixed_evidence_answer_reviews",
        "dataset_sha256": digest,
        "run_sha256": result_hash,
        "case_ids": bundle["case_ids"],
        "rubric_scale": "Each dimension is 0 (incorrect/unsupported), 1 (partially correct or incomplete), or 2 (fully supported and complete).",
        "reviews": reviews,
    }
    args.out.mkdir(parents=True, exist_ok=False)
    _write_json(args.out / "reviews.json", envelope)
    (args.out / "review-instructions.md").write_text(
        "# 人工回答复核说明\n\n"
        "请逐题对照来源 PDF 和题目中的复核要点，填写 reviews.json 的 reviews 数组。\n"
        "每项 grounding、citation、conditions 填 0、1、2；未复核保持 null。\n"
        "只填写实际复核人的姓名和日期；不要代填。只有三项都为 2 才计为完全正确。\n"
        "生成阶段的引用结构检查不判断语义蕴含。\n",
        encoding="utf-8",
    )
    print(json.dumps({"reviews": str((args.out / "reviews.json").resolve()),
                      "case_count": len(selected)}, ensure_ascii=False))
    return 0


def _score(args, cases, digest):
    bundle, selected = _run_bundle(args.results, cases, digest)
    reviews_envelope = _read_json(args.reviews)
    result_hash = hashlib.sha256(args.results.read_bytes()).hexdigest()
    if (not isinstance(reviews_envelope, dict)
            or reviews_envelope.get("schema_version") != 1
            or reviews_envelope.get("benchmark_type") != "fixed_evidence_answer_reviews"):
        raise ValueError("reviews must be a fixed-evidence answer review file")
    if reviews_envelope.get("dataset_sha256") != digest:
        raise ValueError("review dataset SHA-256 differs from the current dataset")
    if reviews_envelope.get("run_sha256") != result_hash:
        raise ValueError("review file is linked to a different run")
    if reviews_envelope.get("case_ids") != bundle["case_ids"]:
        raise ValueError("review case IDs differ from the selected run")
    reviews = reviews_envelope.get("reviews")
    validate_review_rows(reviews, selected)
    report = build_answer_report(selected, bundle["results"], reviews)
    report["provenance"] = {
        "dataset_sha256": digest,
        "run_sha256": result_hash,
        "reviews_sha256": hashlib.sha256(args.reviews.read_bytes()).hexdigest(),
        "provider": bundle.get("provider"),
        "model": bundle.get("model"),
        "prompt_version": bundle.get("prompt_version"),
        "prompt_sha256": bundle.get("prompt_sha256"),
    }
    args.out.mkdir(parents=True, exist_ok=False)
    _write_json(args.out / "report.json", report)
    (args.out / "report.md").write_text(render_answer_markdown(report), encoding="utf-8")
    print(json.dumps({"report": str((args.out / "report.md").resolve()),
                      "strict_accuracy": report["summary"]["strict_accuracy"],
                      "review_coverage_rate": report["summary"]["review_coverage_rate"]}, ensure_ascii=False))
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        cases, digest = _read_dataset(args.dataset)
        if args.command == "validate":
            return _validate(args, cases, digest)
        if args.command == "run":
            if type(args.limit) is not int or not 1 <= args.limit <= MAX_RUN_CASES:
                raise ValueError(f"limit must be between 1 and {MAX_RUN_CASES}; live calls are intentionally capped")
            if args.case_ids is not None:
                if len(args.case_ids) > MAX_RUN_CASES or len(args.case_ids) != len(set(args.case_ids)):
                    raise ValueError(f"case-ids must contain 1 to {MAX_RUN_CASES} unique IDs")
                by_id = {item["id"]: item for item in cases}
                unknown = [case_id for case_id in args.case_ids if case_id not in by_id]
                if unknown:
                    raise ValueError(f"unknown case ID(s): {', '.join(unknown)}")
                selected = [by_id[case_id] for case_id in args.case_ids]
            else:
                selected = cases[:args.limit]
            if isinstance(args.timeout, bool) or not math.isfinite(args.timeout) or args.timeout <= 0:
                raise ValueError("timeout must be a positive finite number")
            if args.case_ids is None and len(selected) < args.limit:
                raise ValueError("limit exceeds the number of dataset cases")
            pending = [item["id"] for item in selected if item["review_status"] != "approved"]
            if pending:
                raise ValueError(f"{len(pending)} selected cases are pending 人工复核: {', '.join(pending)}")
            if args.out.exists():
                raise ValueError("output directory already exists; choose a new path")
            audit = _validate_source_evidence(selected, args.source_root)
            return asyncio.run(_run_live(args, selected, digest, audit))
        if args.command == "review-template":
            return _review_template(args, cases, digest)
        return _score(args, cases, digest)
    except KeyboardInterrupt:
        parser.exit(130, "evaluation interrupted; run metadata was retained\n")
    except (ValueError, OSError, json.JSONDecodeError) as error:
        parser.exit(2, f"evaluation failed ({type(error).__name__}): {error}\n")
    except Exception as error:
        parser.exit(2, f"evaluation failed ({type(error).__name__}); inspect the local run metadata\n")


if __name__ == "__main__":
    raise SystemExit(main())
