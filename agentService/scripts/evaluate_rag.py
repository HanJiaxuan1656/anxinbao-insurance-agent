"""Validate PDF-backed labels, run live retrieval ablations, or rescore results."""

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

from app.evaluation.benchmark import MODES, build_report, render_markdown, validate_modes
from app.evaluation.dataset import audit_sources, dataset_summary, load_cases, positive_integer


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("validate", "run", "score"):
        sub = commands.add_parser(command)
        sub.add_argument("--dataset", type=Path, default=PROJECT_ROOT / "data/evaluation/insurance_rag.seed.jsonl")
        if command != "score":
            sub.add_argument("--source-root", type=Path, default=PROJECT_ROOT / "data/raw/kb")
        if command == "validate":
            sub.add_argument("--check-sources", action="store_true", help="verify local PDF hashes")
            sub.add_argument("--verify-pdf", action="store_true", help="verify physical page evidence with optional pypdf")
        else:
            sub.add_argument("--allow-pending", action="store_true", help="explicitly allow provisional labels")
            sub.add_argument("--out", type=Path, required=True, help="new output directory; never overwritten")
            sub.add_argument("--cutoffs", type=int, nargs="+", help="parent-context cutoffs, each <= child k")
        if command == "run":
            sub.add_argument("--modes", choices=MODES, nargs="+", default=list(MODES))
            sub.add_argument("--k", type=int, default=5, help="child result limit before parent deduplication")
            sub.add_argument("--fetch-k", type=int, default=10, help="candidate budget per recall channel")
            sub.add_argument("--timeout", type=float, default=60.0, help="per-query timeout, seconds")
            sub.add_argument("--limit", type=int, help="first N cases for a smoke run")
        elif command == "score":
            sub.add_argument("--results", type=Path, required=True, help="run.json from a previous run")
    return parser


def _write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _cutoffs(values, k):
    values = values if values is not None else [value for value in (1, 3, 5) if value <= k]
    if not values or len(values) != len(set(values)):
        raise ValueError("cutoffs must contain unique positive integers")
    for value in values:
        positive_integer(value, "cutoff")
        if value > k:
            raise ValueError("cutoff cannot exceed the child result limit k")
    return values


def _make_report(cases, bundle, cutoffs):
    report = build_report(cases, bundle["records"], modes=bundle["configuration"]["modes"], cutoffs=cutoffs)
    report["provenance"] = {key: value for key, value in bundle.items() if key != "records"}
    return report


def _save_report(output, report):
    _write_json(output / "report.json", report)
    (output / "report.md").write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"report": str((output / "report.json").resolve()),
                      "label_status": report["label_status"], "case_count": report["case_count"]}, ensure_ascii=False))
    return 1 if any(value["error_count"] or value["missing_count"] or value["scope_violation_count"]
                    for value in report["modes"].values()) else 0


def _recover_journal(journal):
    rows, discarded_tail_bytes = [], 0
    lines = journal.read_bytes().splitlines(keepends=True)
    for index, line in enumerate(lines):
        unterminated_tail = index == len(lines) - 1 and not line.endswith((b"\n", b"\r"))
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError as error:
            if not (unterminated_tail and error.reason == "unexpected end of data"
                    and error.end == len(line)):
                raise
            discarded_tail_bytes = len(line)
            break
        if not text.strip():
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError:
            # A write can be interrupted before its final JSON and newline finish.
            if not unterminated_tail:
                raise
            discarded_tail_bytes = len(line)
            break
        rows.append(row)
    return rows, discarded_tail_bytes


def _score(args, cases, digest):
    bundle = json.loads(args.results.read_text(encoding="utf-8-sig"))
    if not isinstance(bundle, dict) or bundle.get("schema_version") != 1:
        raise ValueError("results must be a schema_version=1 run bundle")
    if bundle.get("dataset_sha256") != digest:
        raise ValueError("dataset SHA-256 differs from the recorded experiment")
    config = bundle.get("configuration")
    if not isinstance(config, dict):
        raise ValueError("results must include configuration")
    config["modes"] = validate_modes(config.get("modes", []))
    positive_integer(config.get("k"), "configuration.k")
    positive_integer(config.get("fetch_k"), "configuration.fetch_k")
    if not config["k"] <= config["fetch_k"] <= 1000:
        raise ValueError("recorded budgets must satisfy k <= fetch_k <= 1000")
    if "case_ids" in bundle:
        identifiers = bundle["case_ids"]
        index = {case["id"]: case for case in cases}
        if (not isinstance(identifiers, list) or not identifiers or
                any(not isinstance(value, str) or value not in index for value in identifiers) or
                len(identifiers) != len(set(identifiers))):
            raise ValueError("run case_ids must be unique dataset identifiers")
        cases = [index[identifier] for identifier in identifiers]
    if bundle.get("status") in {"running", "failed", "interrupted"}:
        journal = args.results.parent / "records.jsonl"
        if journal.is_file():
            rows, discarded = _recover_journal(journal)
            bundle["records"] = rows
            bundle["discarded_tail_bytes"] = discarded
            bundle["journal_recovery"] = {
                "source": journal.name, "records_loaded": len(rows),
                "discarded_incomplete_tail": bool(discarded),
            }
            if discarded:
                print(f"recovered {len(rows)} journal records; discarded {discarded} incomplete tail bytes",
                      file=sys.stderr)
    if not isinstance(bundle.get("records"), list):
        raise ValueError("results.records must be a list")
    report = _make_report(cases, bundle, _cutoffs(args.cutoffs, config["k"]))
    args.out.mkdir(parents=True, exist_ok=False)
    return _save_report(args.out, report)


def _run(args, cases, digest):
    modes = validate_modes(args.modes)
    positive_integer(args.k, "k")
    positive_integer(args.fetch_k, "fetch_k")
    if not args.k <= args.fetch_k <= 1000:
        raise ValueError("require 1 <= k <= fetch_k <= 1000")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    if args.limit is not None:
        positive_integer(args.limit, "limit")
        cases = cases[:args.limit]
    cutoffs = _cutoffs(args.cutoffs, args.k)
    audit = audit_sources(cases, args.source_root)
    if audit["issue_count"]:
        raise ValueError("source PDF SHA-256 audit failed; run validate --check-sources")
    bundle = {"schema_version": 1, "status": "running",
              "created_at": datetime.now(timezone.utc).isoformat(),
              "dataset_sha256": digest, "case_ids": [case["id"] for case in cases],
              "implementation_sha256": {relative: hashlib.sha256((PROJECT_ROOT / relative).read_bytes()).hexdigest()
                  for relative in ("scripts/evaluate_rag.py", "app/evaluation/dataset.py",
                                   "app/evaluation/benchmark.py", "app/evaluation/live.py",
                                   "app/rag/retriever.py", "app/rag/vector_store.py")},
              "configuration": {"modes": modes, "k": args.k, "fetch_k": args.fetch_k,
                                "timeout_seconds": args.timeout, "mode_order": "cyclic_per_case"},
              "source_audit": audit, "records": []}
    args.out.mkdir(parents=True, exist_ok=False)
    _write_json(args.out / "run.json", bundle)
    try:
        from app.evaluation.live import run_live
        with (args.out / "records.jsonl").open("x", encoding="utf-8") as journal:
            def record(row):
                journal.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
                journal.flush()
                print(f"{row['case_id']} {row['mode']}: {row['error'] or 'ok'}", file=sys.stderr, flush=True)
            rows, metadata = asyncio.run(run_live(cases, modes=modes, k=args.k, fetch_k=args.fetch_k,
                                                  timeout=args.timeout, on_result=record))
        bundle.update(status="completed", records=rows, runtime=metadata)
    except BaseException as error:
        bundle.update(status="interrupted" if isinstance(error, KeyboardInterrupt) else "failed",
                      failure_type=type(error).__name__)
        _write_json(args.out / "run.json", bundle)
        raise
    _write_json(args.out / "run.json", bundle)
    return _save_report(args.out, _make_report(cases, bundle, cutoffs))


def main(argv=None):
    # UTF-8 keeps JSON output portable under Windows and redirected subprocesses.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        cases = load_cases(args.dataset, allow_pending=args.command == "validate" or args.allow_pending)
        digest = hashlib.sha256(args.dataset.read_bytes()).hexdigest()
        if args.command == "validate":
            summary = {"dataset_sha256": digest, **dataset_summary(cases)}
            if args.check_sources or args.verify_pdf:
                summary["source_audit"] = audit_sources(cases, args.source_root, verify_pdf=args.verify_pdf)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 1 if summary.get("source_audit", {}).get("issue_count", 0) else 0
        return _run(args, cases, digest) if args.command == "run" else _score(args, cases, digest)
    except (ValueError, OSError) as error:
        if args.command == "run" and getattr(args, "out", Path()).joinpath("run.json").is_file():
            # A live provider's error message may contain credentials.
            parser.exit(2, f"live experiment failed ({type(error).__name__}); inspect service logs and run.json\n")
        parser.exit(2, f"{error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "interrupted; partial results remain in records.jsonl\n")
    except Exception as error:
        parser.exit(2, f"experiment failed ({type(error).__name__}); inspect local service logs\n")


if __name__ == "__main__":
    raise SystemExit(main())
