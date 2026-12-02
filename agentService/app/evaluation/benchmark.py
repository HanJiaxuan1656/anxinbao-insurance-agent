"""Retrieval metrics and experiment execution, with no provider dependencies."""

from __future__ import annotations

import asyncio
import math
from collections import defaultdict
from time import perf_counter

from .dataset import normalize_text, positive_integer, validate_case


MODES = ("dense", "bm25", "hybrid", "hybrid_rerank")


def validate_modes(modes) -> list[str]:
    values = list(modes)
    if not values or len(values) != len(set(values)) or any(value not in MODES for value in values):
        raise ValueError(f"modes must be unique members of {MODES}")
    return values


def _finite_nonnegative(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError(f"{field} must be finite and nonnegative")
    return float(value)


def _validate_row(row: dict) -> None:
    if not isinstance(row, dict):
        raise ValueError("result must be an object")
    _finite_nonnegative(row.get("latency_ms"), "latency_ms")
    if row.get("error") is not None and (not isinstance(row["error"], str) or not row["error"].strip()):
        raise ValueError("error must be null or a non-empty error type")
    if not isinstance(row.get("retrieved"), list):
        raise ValueError("retrieved must be a list")
    if row.get("error") and row["retrieved"]:
        raise ValueError("failed results cannot contain successful retrievals")
    for chunk in row["retrieved"]:
        if not isinstance(chunk, dict):
            raise ValueError("retrieved chunks must be objects")
        for field in ("id", "clause_name", "content"):
            if not isinstance(chunk.get(field), str) or not chunk[field].strip():
                raise ValueError(f"retrieved.{field} must be a non-empty string")
        positive_integer(chunk.get("product_id"), "retrieved.product_id")


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _score_case(case: dict, row: dict | None, cutoffs: list[int]) -> dict:
    chunks, seen = [], set()
    if row is not None:
        for chunk in row["retrieved"]:
            if chunk["id"] not in seen:
                seen.add(chunk["id"])
                chunks.append(chunk)
    evidence = {passage["id"]: normalize_text(passage["text"]) for passage in case["evidence"]}
    matches, violations = [], 0
    for chunk in chunks:
        in_scope = chunk["product_id"] == case["product_id"] and chunk["clause_name"] == case["clause_name"]
        violations += not in_scope
        content = normalize_text(chunk["content"])
        matches.append({key for key, text in evidence.items() if in_scope and text in content})
    metrics = {}
    for cutoff in cutoffs:
        selected = matches[:cutoff]
        found = set().union(*selected) if selected else set()
        first = next((rank for rank, hits in enumerate(selected, 1) if hits), None)
        metrics[f"hit_rate@{cutoff}"] = float(bool(found))
        metrics[f"evidence_recall@{cutoff}"] = len(found) / len(evidence)
        metrics[f"mrr@{cutoff}"] = 1 / first if first else 0.0
    return {"case_id": case["id"], "category": case["category"],
            "status": "missing" if row is None else ("error" if row.get("error") else "ok"),
            "error": row.get("error") if row else None,
            "latency_ms": row["latency_ms"] if row else None,
            "retrieved_count": len(chunks), "scope_violation_count": violations,
            "matched_evidence": sorted(set().union(*matches) if matches else set()),
            "metrics": metrics}


def _summarize(items: list[dict]) -> dict:
    latencies = [item["latency_ms"] for item in items if item["latency_ms"] is not None]
    errors = sum(item["status"] == "error" for item in items)
    missing = sum(item["status"] == "missing" for item in items)
    return {
        "case_count": len(items), "success_count": len(items) - errors - missing,
        "error_count": errors, "missing_count": missing,
        "error_rate": (errors + missing) / len(items),
        "scope_violation_count": sum(item["scope_violation_count"] for item in items),
        "latency_ms": {"sample_count": len(latencies), "p50": _percentile(latencies, 0.5),
                       "p95": _percentile(latencies, 0.95)},
        "metrics": {key: sum(item["metrics"][key] for item in items) / len(items)
                    for key in items[0]["metrics"]},
    }


def build_report(cases: list[dict], rows: list[dict], *, modes=MODES, cutoffs=(1, 3, 5)) -> dict:
    modes = validate_modes(modes)
    cutoffs = list(cutoffs)
    if not cases or not cutoffs or len(cutoffs) != len(set(cutoffs)):
        raise ValueError("cases and unique cutoffs must not be empty")
    for cutoff in cutoffs:
        positive_integer(cutoff, "cutoff")
    index = {}
    for case in cases:
        validate_case(case)
        if case["id"] in index:
            raise ValueError("duplicate dataset case id")
        index[case["id"]] = case
    indexed_rows = {}
    for row in rows:
        _validate_row(row)
        pair = (row.get("case_id"), row.get("mode"))
        if pair[0] not in index or pair[1] not in modes:
            raise ValueError("result references an unknown case or mode")
        if pair in indexed_rows:
            raise ValueError("duplicate case/mode result")
        indexed_rows[pair] = row
    summaries, details = {}, []
    for mode in modes:
        items = [_score_case(case, indexed_rows.get((case["id"], mode)), cutoffs) for case in cases]
        categories = defaultdict(list)
        for item in items:
            categories[item["category"]].append(item)
            details.append({"mode": mode, **item})
        summaries[mode] = {**_summarize(items),
                           "categories": {key: _summarize(value) for key, value in sorted(categories.items())}}
    return {"schema_version": 1, "benchmark_type": "retrieval_only",
            "label_status": "provisional" if any(item["review_status"] != "approved" for item in cases) else "reviewed",
            "case_count": len(cases), "cutoffs": cutoffs, "modes": summaries, "cases": details,
            "answer_accuracy": None, "task_success_rate": None, "token_cost": None}


async def run_benchmark(cases: list[dict], retriever, *, modes=MODES, k=5, fetch_k=10,
                        timeout=60.0, on_result=None) -> list[dict]:
    modes = validate_modes(modes)
    positive_integer(k, "k")
    positive_integer(fetch_k, "fetch_k")
    if not k <= fetch_k <= 1000:
        raise ValueError("require 1 <= k <= fetch_k <= 1000")
    if not _finite_nonnegative(timeout, "timeout"):
        raise ValueError("timeout must be positive")
    for case in cases:
        validate_case(case)
    rows = []
    for index, case in enumerate(cases):
        # Rotate execution order to avoid giving one mode every first/cold call.
        offset = index % len(modes)
        for mode in modes[offset:] + modes[:offset]:
            started = perf_counter()
            row = {"case_id": case["id"], "mode": mode, "retrieved": [], "error": None}
            try:
                parents = await asyncio.wait_for(retriever.retrieve(
                    case["query"], k, case["product_id"], mode=mode, fetch_k=fetch_k), timeout)
                row["retrieved"] = [
                    {"id": str(parent.id), "product_id": parent.product_id,
                     "clause_name": parent.clause_name, "content": parent.content,
                     "section_path": list(parent.section_path or [])}
                    for parent in parents
                ]
            except Exception as error:
                # Provider messages may contain URLs, credentials or response bodies.
                row["retrieved"] = []
                row["error"] = type(error).__name__
            row["latency_ms"] = (perf_counter() - started) * 1000
            _validate_row(row)
            rows.append(row)
            if on_result is not None:
                on_result(row)
    return rows


def render_markdown(report: dict) -> str:
    status = "候选标签待复核：本报告仅用于调试，不能作为正式效果结论。" if report["label_status"] == "provisional" else "标签附有人工复核记录；仍应独立检查数据覆盖与样本偏差。"
    keys = list(next(iter(report["modes"].values()))["metrics"])
    lines = ["# RAG 检索评测报告", "", status, "",
             f"样例数：{report['case_count']}。错误和缺失样例计入指标分母。", "",
             "| 模式 | " + " | ".join(keys) + " | 错误/缺失 | p50 ms | p95 ms |",
             "| --- | " + " | ".join(["---:"] * (len(keys) + 3)) + " |"]
    for mode, summary in report["modes"].items():
        values = [f"{summary['metrics'][key]:.4f}" for key in keys]
        latencies = ["—" if summary["latency_ms"][key] is None else f"{summary['latency_ms'][key]:.2f}" for key in ("p50", "p95")]
        lines.append("| " + " | ".join([mode, *values, f"{summary['error_count']}/{summary['missing_count']}", *latencies]) + " |")
    lines.extend(["", "## 指标解释与边界", "",
                  "- Hit@k：前 k 个去重父块是否包含至少一条标注证据。",
                  "- evidence_recall@k：每题前 k 个父块覆盖的标注证据数 / 该题标注证据总数，再对题目取均值；不是对全部相关条款的穷尽召回率。",
                  "- MRR@k：首个含标注证据的父块排名倒数，未命中为 0。",
                  "- 证据仅做 Unicode NFKC 与空白归一化的包含匹配，保留金额小数点等标点；这是文本覆盖代理指标，需要人工分析语义等价与抽取误差。",
                  "- 证据必须同时匹配产品 ID 和条款文件名。详细 JSON 包含越界召回数、分类指标与逐题失败。",
                  "- 延迟包含查询向量化、检索/重排和父块回查，不含客户端初始化；按实测请求计算，含失败请求，缺失记录没有延迟样本。",
                  "- 本报告不测量回答正确率、引用蕴含、Agent 任务成功率或 token 成本；这些字段保持 null，不得用检索命中率替代。",
                  "- 当前 k 截断发生在子块层，父块去重后可能少于 k；四种模式使用相同子块返回上限和候选预算。", ""])
    return "\n".join(lines)
