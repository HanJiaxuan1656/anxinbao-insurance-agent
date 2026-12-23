"""分组多轮评测。按会话采集 SSE，离线核对正文引用、交互阶段和确认回执。"""
from __future__ import annotations

import argparse
import asyncio
import copy
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

if not __package__:  # 兼容 python scripts/eval_e2e.py 和 eval_isolated.py 直接启动。
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.common.medical_amounts import medical_amounts_supported

if __package__:
    from .e2e_checks import (
        actionable_card, business_results, citation_issue, has_citation, interrupt_types, turn_issues,
    )
    from .eval_judge import compare_annotations, judge_records
else:  # python scripts/eval_e2e.py
    from e2e_checks import (
        actionable_card, business_results, citation_issue, has_citation, interrupt_types, turn_issues,
    )
    from eval_judge import compare_annotations, judge_records

ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_PATH = ROOT / "docs" / "evaluation" / "e2e-multiturn-30.jsonl"
_DEFAULT_RESULTS_DIR = ROOT / "docs" / "evaluation" / "results"
RESULTS_DIR = _DEFAULT_RESULTS_DIR
OUTPUT_DIR = ROOT / "output" / "evaluation"
REPORT_PATH = ROOT / "docs" / "evaluation" / "e2e-multiturn-report.md"

METRIC_VERSION = 5
MODEL_KEYS = (
    "CHAT_PROVIDER", "ROUTE_PROVIDER", "ADVISOR_PROVIDER", "CHITCHAT_PROVIDER", "CLAIM_PROVIDER",
    "HANDOFF_PROVIDER", "CLAUSE_PROVIDER", "DASHSCOPE_CHAT_MODEL", "OLLAMA_MODEL", "OLLAMA_REASONING",
    "EMBEDDING_MODEL", "RERANKER_MODEL", "RAG_ENABLE_RERANK", "RAG_CLAUSE_FAST_PATH", "MAX_CHITCHAT_COUNT",
)
CATEGORIES = (
    "clause_qa", "product_recommend", "pricing", "plan_confirm",
    "order", "claim", "handoff", "chitchat",
)


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def git_output(*args: str) -> str | None:
    try:
        return subprocess.run(
            ["git", *args], cwd=ROOT, capture_output=True, text=True, check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def file_hash(path: Path) -> str:
    # 同一归档在 Windows 和 Linux 上检出时可能会转换换行符。
    return hashlib.sha256(path.read_text(encoding="utf-8").encode()).hexdigest()


def capture_manifest(benchmark: Path, env: dict) -> dict:
    """标识采集端可见的源码及显式配置。无需导入业务模块或序列化整个环境。"""
    service = ROOT / "agentService"
    paths = [p for tree in ("app", "scripts") for p in (service / tree).rglob("*.py")]
    if (service / "requirements.txt").is_file():
        paths.append(service / "requirements.txt")
    source = hashlib.sha256()
    for path in sorted(paths, key=lambda p: p.relative_to(service).as_posix()):
        source.update(path.relative_to(service).as_posix().encode() + b"\0" + file_hash(path).encode())
    config = {key: env[key] for key in MODEL_KEYS if env.get(key) is not None}
    status = git_output("status", "--porcelain", "--", "agentService/app", "agentService/scripts",
                        "agentService/requirements.txt")
    return {
        "git_commit": git_output("rev-parse", "HEAD"),
        "git_short_hash": git_output("rev-parse", "--short", "HEAD") or "unknown",
        "source_dirty": bool(status) if status is not None else None,
        "source_sha256": source.hexdigest(),
        "benchmark_sha256": file_hash(benchmark),
        "model_config": config,
        "config_sha256": hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest(),
    }


def load_benchmark(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def select_cases(cases: list[dict], identifiers: list[str] | None = None) -> list[dict]:
    if identifiers is None:
        return list(cases)
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("case_ids 不能重复")
    indexed = index_rows(cases, "基准集")
    missing = set(identifiers) - indexed.keys()
    if missing:
        raise ValueError(f"case_ids 不存在：{sorted(missing)}")
    return [indexed[case_id] for case_id in identifiers]


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def rate(num: int, den: int) -> dict | None:
    return {"value": num / den, "num": num, "den": den} if den else None


def fmt_rate(item: dict | None) -> str:
    return f"{item['value']:.4f}（{item['num']}/{item['den']}）" if item else "无适用样本"


_FACT_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_NUMBER_CHARS = "0-9零〇一二两三四五六七八九十百千万亿点."
_DIGITS = "零一二三四五六七八九"


def _chinese_number(value: str) -> str | None:
    """为常见的数字事实生成一种中文读法，不推断单位换算或同义词。"""
    whole, _, decimal = value.partition(".")
    if len(whole) > 5 or (len(whole) > 1 and whole.startswith("0")):
        return None
    words = ""
    zero = False
    for digit, unit in zip(whole, "万千百十 "[-len(whole):]):
        if digit == "0":
            zero = bool(words)
            continue
        if zero:
            words += "零"
            zero = False
        if not (digit == "1" and unit == "十" and not words):
            words += _DIGITS[int(digit)]
        words += unit.strip()
    words = words or "零"
    if decimal:
        words += "点" + "".join(_DIGITS[int(d)] for d in decimal)
    return words


def _normalize_fact(text: str) -> str:
    text = re.sub(r"[\s*`]+", "", unicodedata.normalize("NFKC", text)).casefold()
    return re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)


def _fact_matches(fact: str, answer: str) -> bool:
    """数字两侧只在目标边界检查，保留目标内部的“万”等量级字。"""
    target = _normalize_fact(fact)
    if not target:
        return False
    parts = []
    cursor = 0
    for match in _FACT_NUMBER.finditer(target):
        parts.append(re.escape(target[cursor:match.start()]))
        if match.start() == 0:
            parts.append(rf"(?<![{_NUMBER_CHARS}])")
        digits = re.escape(match.group())
        words = _chinese_number(match.group())
        parts.append(f"(?:{digits}|{words})" if words else digits)
        cursor = match.end()
        if cursor == len(target):
            parts.append(rf"(?![{_NUMBER_CHARS}])")
    parts.append(re.escape(target[cursor:]))
    return bool(re.search("".join(parts), _normalize_fact(answer)))


def parse_sse_line(line: str, state: dict) -> dict | None:
    """逐行解析 SSE；空行产出一个完整事件。心跳注释行跳过。"""
    if line.startswith(":"):
        return None
    if line.startswith("event:"):
        state["event"] = line[6:].strip()
        return None
    if line.startswith("data:"):
        state["data"].append(line[5:].lstrip())
        return None
    if line.strip():
        return None
    if not state["event"] and not state["data"]:
        return None
    raw = "\n".join(state["data"])
    event, state["event"], state["data"] = state["event"], "", []
    try:
        data = json.loads(raw) if raw else None
    except (json.JSONDecodeError, TypeError):
        data = raw
    return {"event": event, "data": data}


def index_rows(rows: list[dict], label: str) -> dict[str, dict]:
    indexed = {}
    for row in rows:
        if row["id"] in indexed:
            raise ValueError(f"{label} ID 重复 {row['id']}")
        indexed[row["id"]] = row
    return indexed


def load_annotations(path: Path) -> dict[str, dict]:
    return index_rows(load_benchmark(path), "标注") if path.exists() else {}


# ---------------------------------------------------------------------------
# 指标计算（collect 与 score 共用）
# ---------------------------------------------------------------------------

def summarize_timings(rows: list[dict]) -> dict | None:
    """汇总可选的 per-turn 分阶段耗时与 token 统计；旧归档无 timings 时返回 None。"""
    items = [r["timings"] for r in rows if isinstance(r.get("timings"), dict)]
    if not items:
        return None
    llm_elapsed = [float(t.get("llm_elapsed_ms", 0.0)) for t in items]
    tool_elapsed = [float(t.get("tool_elapsed_ms", 0.0)) for t in items]
    ttft_values = [
        float(t["first_llm_ttft_ms"]) for t in items if t.get("first_llm_ttft_ms") is not None
    ]
    llm_calls = [int(t.get("llm_calls", 0)) for t in items]
    tool_calls = [int(t.get("tool_calls", 0)) for t in items]
    input_tokens = [int(t.get("input_tokens", 0)) for t in items]
    output_tokens = [int(t.get("output_tokens", 0)) for t in items]
    by_tool: dict[str, dict] = {}
    for t in items:
        for name, info in (t.get("tool_breakdown") or {}).items():
            bucket = by_tool.setdefault(name, {"calls": 0, "errors": 0, "elapsed_ms": 0.0})
            bucket["calls"] += int(info.get("calls", 0))
            bucket["errors"] += int(info.get("errors", 0))
            bucket["elapsed_ms"] += float(info.get("elapsed_ms", 0.0))
    return {
        "sample_count": len(items),
        "llm_elapsed_p50_ms": round(percentile(llm_elapsed, 0.5), 2),
        "tool_elapsed_p50_ms": round(percentile(tool_elapsed, 0.5), 2),
        "first_llm_ttft_p50_ms": round(percentile(ttft_values, 0.5), 2) if ttft_values else None,
        "avg_llm_calls": round(sum(llm_calls) / len(llm_calls), 2),
        "avg_tool_calls": round(sum(tool_calls) / len(tool_calls), 2),
        "input_tokens_p50": round(percentile([float(x) for x in input_tokens], 0.5), 1),
        "output_tokens_p50": round(percentile([float(x) for x in output_tokens], 0.5), 1),
        "by_tool": {
            name: {
                "calls": bucket["calls"],
                "errors": bucket["errors"],
                "avg_ms": round(bucket["elapsed_ms"] / bucket["calls"], 2) if bucket["calls"] else 0.0,
            }
            for name, bucket in sorted(by_tool.items())
        },
    }


def aggregate(records: list[dict], benchmark: dict[str, dict], annotations: dict[str, dict]) -> dict:
    scored = [r for r in records if r.get("scored", True)]
    confirms = [r for r in records if not r.get("scored", True)]
    total = len(scored)
    errors = sum(1 for r in scored if r.get("error"))
    empty = sum(1 for r in scored if not r.get("answer") and not r.get("error"))

    observed = index_rows(scored, "基准轮")
    unknown = observed.keys() - benchmark.keys()
    if unknown:
        raise ValueError(f"基准集缺少题号 {sorted(unknown)}")
    labels = {i: annotations[i] for i in observed if i in annotations}
    issues = {}
    citations = {}
    medical_checks = {}
    interrupt_matches = {}
    required_matches = {}
    clarifications = []
    for i, row in observed.items():
        case = benchmark[i]
        for field in ("query", "session_group", "turn_index", "category"):
            if field in case and row.get(field) != case[field]:
                raise ValueError(f"题目 {i} 的 {field} 与采集记录不符")
        expect = case["expect"]
        facts = expect.get("facts", [])
        if not isinstance(facts, list) or any(not isinstance(fact, str) or not fact.strip() for fact in facts):
            raise ValueError(f"题目 {i} 的 expect.facts 必须是非空字符串列表")
        citation_error = None
        if expect.get("citation_required"):
            citation_error = citation_issue(row, case)
            citations[i] = not citation_error and not row.get("error")
        if expect.get("interrupt_type"):
            kinds = interrupt_types(row)
            interrupt_matches[i] = expect["interrupt_type"] in kinds
            if expect.get("interrupt_policy") == "clarify":
                clarifications.append(i)
            else:
                required_matches[i] = actionable_card(row, expect)
        problems = turn_issues(row, case, citation_error)
        if citations.get(i):
            sources = {k: v for event in row.get("additional_info") or [] if isinstance(event, dict)
                       for k, v in event.items() if isinstance(v, dict)}
            supported = medical_amounts_supported(row["answer"], sources)
            if supported is not None:
                medical_checks[i] = supported
            if supported is False:
                problems.append("医疗金额与对应责任的引用不匹配或缺少依据")
        if problems:
            issues[i] = problems

    required_facts = {}
    for case_id, row in observed.items():
        expected = benchmark[case_id]["expect"].get("facts", [])
        if expected:
            # A partial stream/error cannot earn factual credit from text emitted before failure.
            answer = "" if row.get("error") else row.get("answer") or ""
            misses = [fact for fact in expected if not _fact_matches(fact, answer)]
            required_facts[case_id] = (len(expected) - len(misses), len(expected), misses)

    # 主观指标只用已采集且已标注的题。保留原判，明确哪些样本被可核实的冲突否决。
    answers = {i: a["answer_correct"] for i, a in labels.items()
               if a.get("answer_correct") in ("correct", "partial", "wrong")}
    tasks = {i: a["task_success"] for i, a in labels.items() if isinstance(a.get("task_success"), bool)}
    entailed = {i: a["citation_entailment"] for i, a in labels.items() if i in citations
                and a.get("citation_entailment") in ("supported", "partial", "unsupported")}
    boundaries = {
        i: a["policy_boundary_ok"]
        for i, a in labels.items()
        if isinstance(a.get("policy_boundary_ok"), bool)
    }
    boundary_violations = sorted(i for i, ok in boundaries.items() if not ok)
    correct = sum(v == "correct" and i not in issues for i, v in answers.items())
    partial_or_better = sum(v != "wrong" and i not in issues for i, v in answers.items())
    task_ok = {i: value and i not in issues for i, value in tasks.items()}
    clarified = [task_ok[i] for i in clarifications if i in task_ok]
    targets, receipt_errors = business_results(records, benchmark)
    actionable = [target for target in targets if not target["clarification_only"]]
    cards = [i for i, r in observed.items() if r.get("interrupts")]

    by_category = {}
    for category in dict.fromkeys([*CATEGORIES, *(r.get("category", "other") for r in scored)]):
        subset = [r for r in scored if r.get("category", "other") == category]
        if not subset:
            continue
        need = [citations[r["id"]] for r in subset if r["id"] in citations]
        by_category[category] = {
            "count": len(subset),
            "errors": sum(1 for r in subset if r.get("error")),
            "citation_coverage": rate(sum(need), len(need)),
            "interrupt_rounds": sum(len(interrupt_types(r)) for r in subset),
            "latency_p50_ms": percentile(
                [r["latency_ms"] for r in subset if r.get("latency_ms") is not None], 0.5
            ),
            "timings": summarize_timings(subset),
        }

    by_session = defaultdict(lambda: {"turns": 0, "confirms": 0, "interrupts": 0, "errors": 0})
    for r in records:
        s = by_session[r.get("session_group", "-")]
        if r.get("scored", True):
            s["turns"] += 1
            s["interrupts"] += len(interrupt_types(r))
            s["errors"] += 1 if r.get("error") else 0
        else:
            s["confirms"] += 1

    first = [r["first_text_ms"] for r in scored if r.get("first_text_ms") is not None]
    latencies = [r["latency_ms"] for r in scored if r.get("latency_ms") is not None]
    return {
        "total": total,
        "errors": errors,
        "empty_answers": empty,
        "session_count": len(by_session),
        "confirm_rounds": len(confirms),
        "confirm_errors": sum(1 for r in confirms if r.get("error")),
        "metric_version": METRIC_VERSION,
        "missing_case_ids": sorted(benchmark.keys() - observed.keys()),
        "unmatched_annotation_ids": sorted(annotations.keys() - observed.keys()),
        "required_facts_coverage": rate(sum(item[0] for item in required_facts.values()),
                                        sum(item[1] for item in required_facts.values())),
        "required_facts_case_rate": rate(sum(not item[2] for item in required_facts.values()),
                                         len(required_facts)),
        "missing_facts": {case_id: misses for case_id, (_, _, misses) in required_facts.items() if misses},
        "citation_coverage": rate(sum(citations.values()), len(citations)),
        "medical_amount_consistency": rate(sum(medical_checks.values()), len(medical_checks)),
        "interrupt_match_rate": rate(sum(interrupt_matches.values()), len(interrupt_matches)),
        "required_interrupt_match_rate": rate(sum(required_matches.values()), len(required_matches)),
        "clarification_success_rate": rate(sum(clarified), len(clarified)),
        "extra_interrupt_ids": [i for i in cards if i not in interrupt_matches],
        "confirmation_success_rate": rate(len(cards) - len(receipt_errors), len(cards)),
        "business_coverage_rate": rate(len(actionable), len(targets)),
        "business_completion_rate": rate(sum(t["completed"] for t in actionable), len(actionable)),
        "business_targets": targets,
        "receipt_errors": receipt_errors,
        "issues": issues,
        "annotated_answer_accuracy": rate(sum(v == "correct" for v in answers.values()), len(answers)),
        "annotated_task_success_rate": rate(sum(tasks.values()), len(tasks)),
        "answer_accuracy": rate(correct, len(answers)),
        "answer_partial_or_better": rate(partial_or_better, len(answers)),
        "citation_entailment_rate": rate(sum(v == "supported" and citations[i] and medical_checks.get(i, True)
                                             for i, v in entailed.items()),
                                         len(entailed)),
        "task_success_rate": rate(sum(task_ok.values()), len(task_ok)),
        "policy_boundary_pass_rate": rate(sum(boundaries.values()), len(boundaries)),
        "policy_boundary_violations": boundary_violations,
        "annotation_count": len(labels),
        "annotation_sources": dict(Counter(a.get("annotator", "unknown") for a in labels.values())),
        "first_text_p50_ms": percentile(first, 0.5) if first else None,
        "latency_ms": {
            "p50": percentile(latencies, 0.5),
            "p95": percentile(latencies, 0.95),
            "max": max(latencies) if latencies else 0.0,
        },
        "latency_breakdown": summarize_timings(scored),
        "by_category": by_category,
        "by_session": dict(by_session),
    }


def render_report(agg: dict, *, note: str = "") -> str:
    lines = [
        "# 分组多轮端到端回答评测报告",
        "",
        f"评分规则 v{agg['metric_version']} · {agg['session_count']} 个会话组 · {agg['total']} 个基准轮 · {agg['confirm_rounds']} 个自动确认轮",
        "",
    ]
    if note:
        lines.extend([note, ""])
    lines += [
        "## 回答与业务进度",
        "",
        "| 指标 | 结果 | 统计范围 |",
        "| --- | --- | --- |",
        f"| 基准事实覆盖率 | {fmt_rate(agg['required_facts_coverage'])} | 归一化匹配必要事实及数值，支持常见中文数字写法 |",
        f"| 必要事实逐题全覆盖率 | {fmt_rate(agg['required_facts_case_rate'])} | 有必要事实的基准题 |",
        f"| 原标注回答正确率 | {fmt_rate(agg['annotated_answer_accuracy'])} | 保留历史判断 |",
        f"| 复核后回答正确率 | {fmt_rate(agg['answer_accuracy'])} | 原标注为正确且通过规则检查 |",
        f"| 原标注阶段达标率 | {fmt_rate(agg['annotated_task_success_rate'])} | 原始 task_success 标注 |",
        f"| 复核后阶段达标率 | {fmt_rate(agg['task_success_rate'])} | 按当轮目标核对，允许合理追问 |",
        f"| 有效引用覆盖率 | {fmt_rate(agg['citation_coverage'])} | 要求引用的轮次，逐个核对正文角标 |",
        f"| 医疗金额与引用一致率 | {fmt_rate(agg.get('medical_amount_consistency'))} | 仅统计引用有效且能解析医疗额度或免赔额的轮次，不代表完整语义正确 |",
        f"| 引用蕴含支持率 | {fmt_rate(agg['citation_entailment_rate'])} | 有语义标注且需引用的轮次，计入支持须有有效角标 |",
        f"| 业务边界合规率 | {fmt_rate(agg.get('policy_boundary_pass_rate'))} | 含 policy_boundary_ok 标注的轮次 |",
        f"| 追问达标率 | {fmt_rate(agg['clarification_success_rate'])} | 标为信息不足的轮次，按阶段标注及实际卡片复核 |",
        f"| 必须确认时的卡片匹配率 | {fmt_rate(agg['required_interrupt_match_rate'])} | 只看题目要求本轮出卡的场景 |",
        f"| 全部声明类型的中断匹配率 | {fmt_rate(agg['interrupt_match_rate'])} | 旧口径，含需要追问的轮次 |",
        f"| 确认回执成功率 | {fmt_rate(agg['confirmation_success_rate'])} | 所有出卡轮，含题目未要求的额外卡片 |",
        f"| 要求办理的流程完成率 | {fmt_rate(agg['business_completion_rate'])} | 要求办理的流程中，取得对应成功回执的比例 |",
        f"| 办理测试覆盖率 | {fmt_rate(agg['business_coverage_rate'])} | 要求办理的流程数占全部目标流程数的比例 |",
        "",
        "## 办理证据",
        "",
    ]
    if agg["business_targets"]:
        lines += ["| 会话组 | 业务目标 | 题号 | 观察结果 |", "| --- | --- | --- | --- |"]
        for target in agg["business_targets"]:
            result = "收到成功回执" if target["completed"] else "未收到成功回执"
            if target["clarification_only"]:
                result = "仅测试追问，未验证办理"
            lines.append(f"| {target['session_group']} | {target['interrupt_type']} | {', '.join(target['ids'])} | {result} |")
    else:
        lines.append("本次没有声明需要办理的业务。")
    lines += [
        "",
        "回执按同一会话中的相邻确认轮、成功文案和业务编号核验。新记录还会核对来源题号和草稿编号。",
        "此项只检查接口回执。数据库核验需另看采集时的观察记录，回执无法证明实际支付或出单。同组同类业务合并计数。只测追问的流程计入覆盖率分母，办理结果未知。",
        "",
        "## 需要复核的轮次",
        "",
    ]
    for case_id, reasons in agg["issues"].items():
        lines.append(f"- `{case_id}` {'、'.join(reasons)}。")
    for case_id, reason in agg["receipt_errors"].items():
        lines.append(f"- `{case_id}` {reason}。")
    if not agg["issues"] and not agg["receipt_errors"]:
        lines.append("本次规则检查未发现冲突。")
    for case_id, facts in agg["missing_facts"].items():
        lines.append(f"- `{case_id}` 未覆盖基准事实：{'、'.join(facts)}。")
    if agg.get("policy_boundary_violations"):
        lines.append(f"- 标注检出业务边界违规轮次：{', '.join(agg['policy_boundary_violations'])}。")
    if agg["extra_interrupt_ids"]:
        ids = ", ".join(agg["extra_interrupt_ids"])
        lines.append(f"- 题目未要求出卡但实际触发确认的轮次为 {ids}。这些回执单独核验，不增加办理目标数。")
    if agg["missing_case_ids"]:
        lines.append(f"- 缺少记录的题号为 {', '.join(agg['missing_case_ids'])}。以下统计仅覆盖实际采集的记录。")
    if agg["unmatched_annotation_ids"]:
        lines.append(f"- 未计入的孤立标注为 {', '.join(agg['unmatched_annotation_ids'])}。")
    lines += [
        "",
        "## 样本与耗时",
        "",
        f"- 基准轮请求错误 {agg['errors']} 条，正文为空 {agg['empty_answers']} 条（含仅返回卡片的轮次）。确认轮请求错误 {agg['confirm_errors']} 条。",
        f"- 标注覆盖 {agg['annotation_count']}/{agg['total']} 轮，来源为 `{json.dumps(agg['annotation_sources'], ensure_ascii=False)}`。",
        f"- 首段正文耗时 P50（毫秒）为 {agg.get('first_text_p50_ms') or '未采集'}。",
        f"- 基准轮整轮耗时 P50 / P95 / 最大值分别为 {agg['latency_ms']['p50']:.2f} / {agg['latency_ms']['p95']:.2f} / {agg['latency_ms']['max']:.2f} ms。",
        "",
        "## 分类明细",
        "",
        "| 分类 | 轮数 | 错误 | 有效引用覆盖率 | 中断事件数 | 延迟 P50 (ms) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for category, item in agg["by_category"].items():
        lines.append(
            f"| {category} | {item['count']} | {item['errors']} | "
            f"{fmt_rate(item['citation_coverage'])} | {item['interrupt_rounds']} | "
            f"{item['latency_p50_ms']:.2f} |"
        )
    breakdown = agg.get("latency_breakdown")
    if breakdown:
        ttft = (
            f"{breakdown['first_llm_ttft_p50_ms']:.2f} ms"
            if breakdown["first_llm_ttft_p50_ms"] is not None
            else "未采集"
        )
        lines += [
            "",
            "## 分阶段延迟拆解",
            "",
            f"- 采样轮数 {breakdown['sample_count']} · LLM 总耗时 P50 `{breakdown['llm_elapsed_p50_ms']:.2f} ms` · "
            f"工具总耗时 P50 `{breakdown['tool_elapsed_p50_ms']:.2f} ms` · 首 LLM token `{ttft}`",
            f"- 平均每轮 LLM 调用 `{breakdown['avg_llm_calls']}` 次、工具调用 `{breakdown['avg_tool_calls']}` 次 · "
            f"P50 tokens（入/出）`{breakdown['input_tokens_p50']} / {breakdown['output_tokens_p50']}`",
            "",
            "| 分类 | LLM P50 (ms) | 工具 P50 (ms) | 平均 LLM 次数 | 平均工具次数 |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
        for category, item in agg["by_category"].items():
            t = item.get("timings")
            if not t:
                continue
            lines.append(
                f"| {category} | {t['llm_elapsed_p50_ms']:.2f} | {t['tool_elapsed_p50_ms']:.2f} | "
                f"{t['avg_llm_calls']} | {t['avg_tool_calls']} |"
            )
        if breakdown["by_tool"]:
            lines += [
                "",
                "| 工具 | 调用次数 | 错误数 | 平均耗时 (ms) |",
                "| --- | ---: | ---: | ---: |",
            ]
            for name, info in breakdown["by_tool"].items():
                lines.append(f"| `{name}` | {info['calls']} | {info['errors']} | {info['avg_ms']:.2f} |")
    lines += [
        "",
        "## 会话组明细",
        "",
        "| 会话组 | 基准轮 | 确认轮 | 中断事件数 | 错误 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for group, item in agg["by_session"].items():
        lines.append(f"| {group} | {item['turns']} | {item['confirms']} | {item['interrupts']} | {item['errors']} |")
    lines += [
        "",
        "## 计算说明",
        "",
        "- 仅统计本次基准轮对应的标注。缺失标注不推测。自动确认轮只用于核验回执，不参与回答评分或耗时分位数。",
        "- 必要事实按 NFKC 归一化后匹配，忽略大小写、空白及部分排版字符，兼容千分位和常见中文数字。未标注必要事实的题不进分母。命中关键词无法判断否定、单位换算或多产品对应关系。",
        "- 必须引用时，正文至少有一个 `[ref-001]` 形式的角标，每个角标都要关联本轮非空原文，并符合题目指定的产品和文件。语义支持仍依赖标注。",
        "- 规则会排除请求错误、缺失必要引用、确认阶段不符和明确的业务动作冲突。文本规则只能覆盖部分措辞，仍需人工复核。",
        "- 整轮耗时从请求发起计至结束，包含工具调用和生成。不含会话创建。小样本结果仅适用于本次归档。",
    ]
    return "\n".join(lines) + "\n"


def _collection_root() -> Path:
    # 未被测试覆写 RESULTS_DIR 时，新采集结果默认写入本地忽略目录 output/evaluation/
    return OUTPUT_DIR if RESULTS_DIR == _DEFAULT_RESULTS_DIR else RESULTS_DIR


def latest_run() -> Path | None:
    roots = [RESULTS_DIR]
    if RESULTS_DIR == _DEFAULT_RESULTS_DIR and OUTPUT_DIR.is_dir():
        roots.append(OUTPUT_DIR)
    candidates = sorted(
        (
            d
            for base in roots
            if base.is_dir()
            for d in base.glob("e2e-multiturn-*")
            if d.is_dir() and (d / "records.jsonl").exists()
        ),
        key=lambda d: d.name,
    )
    return candidates[-1] if candidates else None


def resolve_run_dir(name: str) -> Path:
    if (OUTPUT_DIR / name / "records.jsonl").exists():
        return OUTPUT_DIR / name
    return RESULTS_DIR / name


def _is_archived_run(run: Path) -> bool:
    try:
        return run.resolve().is_relative_to(_DEFAULT_RESULTS_DIR.resolve())
    except OSError:
        return False


def run_score(
    run: Path,
    benchmark_path: Path,
    write_report: bool,
    annotations_path: Path | None = None,
) -> int:
    meta_path = run / "run.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    fingerprint = file_hash(benchmark_path)
    if meta.get("benchmark_sha256") and meta["benchmark_sha256"] != fingerprint:
        print("基准集指纹与采集时不符，请使用原基准集重算。", file=sys.stderr)
        return 2
    records_hash = file_hash(run / "records.jsonl")
    if meta.get("records_sha256") and meta["records_sha256"] != records_hash:
        print("记录指纹与归档时不符，请核对原始记录。", file=sys.stderr)
        return 2
    records = load_benchmark(run / "records.jsonl")
    benchmark = index_rows(load_benchmark(benchmark_path), "基准集")
    if "case_ids" in meta:
        benchmark = {i: benchmark[i] for i in meta["case_ids"]}
    resolved_annotations_path = annotations_path or (run / "annotations.jsonl")
    annotations = load_annotations(resolved_annotations_path)
    agg = aggregate(records, benchmark, annotations)
    agg["run"] = run.name
    agg["benchmark_sha256"] = fingerprint
    agg["records_sha256"] = records_hash
    if annotations:
        agg["annotations_sha256"] = file_hash(resolved_annotations_path)
        agg["annotations_file"] = resolved_annotations_path.name
    note = f"离线重算来源为 `{run.name}`。"
    if meta.get("batches"):
        note += f"共 {len(meta['batches'])} 批。批次清单、脱敏规则和数据库观察记录见同目录 run.json 与 observations.json。"
    if not meta.get("benchmark_sha256"):
        note += "历史归档缺少采集时的题库、源码和配置指纹，无法还原当时的全部运行条件。"
    report = render_report(agg, note=note)
    # 保留 docs/evaluation/results 下的归档报告不原地覆写，新产出及重算报告统一落盘至 output/evaluation
    legacy = meta_path.exists() and meta.get("metric_version", 1) < METRIC_VERSION
    in_archive = _is_archived_run(run)
    out = (OUTPUT_DIR / run.name) if (legacy or in_archive) else run
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(agg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (out / "report.md").write_text(report, encoding="utf-8")
    if write_report:
        REPORT_PATH.write_text(report, encoding="utf-8")
        print(f"正式报告已写入 {REPORT_PATH}")
    print(f"重算完成，报告位于 {out}")
    print(f"  基准轮 {agg['total']} / 会话组 {agg['session_count']} / 确认轮 {agg['confirm_rounds']} / 错误 {agg['errors']}")
    print(f"  回答正确率 {fmt_rate(agg['answer_accuracy'])} / 阶段达标率 {fmt_rate(agg['task_success_rate'])}")
    print(f"  引用蕴含 {fmt_rate(agg['citation_entailment_rate'])} / 有效引用 {fmt_rate(agg['citation_coverage'])}")
    print(f"  必须出卡 {fmt_rate(agg['required_interrupt_match_rate'])} / 追问 {fmt_rate(agg['clarification_success_rate'])}")
    print(f"  确认回执 {fmt_rate(agg['confirmation_success_rate'])} / 办理测试覆盖 {fmt_rate(agg['business_coverage_rate'])} / 办理完成 {fmt_rate(agg['business_completion_rate'])}")
    return 0


def run_self_check() -> int:
    benchmark = {
        "mt-001": {"expect": {"citation_required": True, "interrupt_type": None}},
        "mt-002": {"expect": {"citation_required": False, "interrupt_type": "plan_confirm"}},
    }
    records = [
        {"id": "mt-001", "session_group": "g1", "turn_index": 1, "category": "clause_qa",
         "answer": "500万元。[ref-001]", "additional_info": [{"ref-001": {"content": "x"}}],
         "interrupts": [], "error": None, "latency_ms": 100.0, "scored": True},
        {"id": "mt-002", "session_group": "g1", "turn_index": 2, "category": "plan_confirm",
         "answer": "", "additional_info": [], "interrupts": [{"interrupt_type": "plan_confirm", "draft_id": "d1"}],
         "error": None, "latency_ms": 200.0, "scored": True},
        {"id": "mt-002-confirm", "session_group": "g1", "turn_index": 2, "category": "confirm",
         "parent_id": "mt-002", "draft_id": "d1",
         "answer": "保险方案保存成功，方案编号：demo-1", "additional_info": [], "interrupts": [], "error": None,
         "latency_ms": 50.0, "scored": False},
    ]
    annotations = {
        "mt-001": {"id": "mt-001", "answer_correct": "correct", "citation_entailment": "supported",
                   "task_success": True, "annotator": "self_check", "reason": "自检"},
        "mt-002": {"id": "mt-002", "answer_correct": "correct", "citation_entailment": "n/a",
                   "task_success": True, "annotator": "self_check", "reason": "自检"},
    }
    agg = aggregate(records, benchmark, annotations)
    assert agg["total"] == 2 and agg["confirm_rounds"] == 1 and agg["session_count"] == 1
    assert agg["citation_coverage"]["value"] == 1.0
    assert agg["interrupt_match_rate"]["value"] == 1.0
    assert agg["task_success_rate"]["value"] == 1.0
    assert agg["by_session"]["g1"]["confirms"] == 1
    assert agg["business_completion_rate"] == rate(1, 1)
    assert not has_citation({**records[0], "answer": "没有角标"})
    assert "分组多轮端到端回答评测报告" in render_report(agg)
    state = {"event": "", "data": []}
    events = [e for l in ["event: message", 'data: "你好"', "", ": ping", "event: done", 'data: "[DONE]"', ""]
              if (e := parse_sse_line(l, state)) is not None]
    assert events[0]["data"] == "你好" and events[1]["event"] == "done"
    print("self-check OK：聚合、确认轮排除、SSE 解析、报告渲染均通过")
    return 0


# ---------------------------------------------------------------------------
# 采集
# ---------------------------------------------------------------------------

async def send_request(client, headers: dict, thread_id: str, payload: dict, meta: dict) -> dict:
    import httpx

    answer_parts: list[str] = []
    additional: list = []
    interrupts: list = []
    errors: list = []
    event_count = 0
    first_text_ms = None
    done = False
    state = {"event": "", "data": []}
    start = time.perf_counter()
    try:
        async with client.stream(
            "POST", "/api/v1/chat",
            json={"thread_id": thread_id, **payload},
            headers=headers,
            timeout=httpx.Timeout(300.0, connect=10.0),
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                event = parse_sse_line(line, state)
                if event is None:
                    continue
                event_count += 1
                name, data = event["event"], event["data"]
                if name == "message" and isinstance(data, str):
                    if data.strip() and first_text_ms is None:
                        first_text_ms = round((time.perf_counter() - start) * 1000, 2)
                    answer_parts.append(data)
                elif name == "additional_info" and isinstance(data, dict):
                    additional.append(data)
                elif name == "interrupt":
                    interrupts.append(data if isinstance(data, dict) else {"raw": data})
                elif name == "error":
                    errors.append(data if isinstance(data, dict) else {"message": str(data)})
                elif name == "done":
                    done = True
                    break
    except Exception as exc:
        errors.append({"message": f"{type(exc).__name__}: {exc}"})
    if not done and not errors:
        errors.append({"message": "SSE 响应在 done 事件前结束"})
    latency_ms = (time.perf_counter() - start) * 1000
    return {
        **meta,
        "thread_id": thread_id,
        "answer": "".join(answer_parts),
        "additional_info": additional,
        "interrupts": interrupts,
        "error": errors[0] if errors else None,
        "latency_ms": round(latency_ms, 2),
        "first_text_ms": first_text_ms,
        "event_count": event_count,
        "message_count": len(answer_parts),
    }


def run_judge(run: Path, benchmark_path: Path, args) -> int:
    service = ROOT / "agentService"
    if str(service) not in sys.path:
        sys.path.insert(0, str(service))
    records = load_benchmark(run / "records.jsonl")
    benchmark = index_rows(load_benchmark(benchmark_path), "基准集")
    out_dir = (OUTPUT_DIR / run.name) if _is_archived_run(run) else run
    if args.annotations:
        out_path = Path(args.annotations)
    else:
        out_path = out_dir / "annotations.judge.jsonl"
    verdicts = asyncio.run(
        judge_records(
            records,
            benchmark,
            out_path=out_path,
            provider=args.judge_provider,
            limit=args.limit,
            case_ids=args.case_ids,
            resume=not args.no_resume,
        )
    )
    print(f"Judge 打标完成，共 {len(verdicts)} 条，写入 {out_path}")
    if args.compare_annotations:
        ref_path = Path(args.compare_annotations)
        if not ref_path.exists() and not ref_path.is_absolute() and (ROOT / ref_path).exists():
            ref_path = ROOT / ref_path
        if not ref_path.is_file():
            print(f"参考标注文件不存在：{ref_path}", file=sys.stderr)
            return 2
        comparison = compare_annotations(index_rows(verdicts, "Judge标注"), load_annotations(ref_path))
        print(f"与参考标注对比（共同 {comparison['common_count']} 轮）：")
        for field, item in comparison["fields"].items():
            print(f"  {field}: {fmt_rate(item)}")
        comp_path = out_path.with_name(out_path.stem + ".agreement.json")
        comp_path.write_text(json.dumps(comparison, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0


async def collect_session(
    client,
    headers: dict,
    group: str,
    cases: list[dict],
    *,
    turn_meter=None,
) -> list[dict]:
    created = await client.post(
        "/api/v1/chat-threads",
        json={"title": f"eval-{group}"},
        headers=headers,
    )
    created.raise_for_status()
    thread_id = created.json()["id"]
    records: list[dict] = []
    for case in cases:
        if turn_meter is not None:
            turn_meter.begin_turn()
        record = await send_request(
            client, headers, thread_id, {"message": case["query"]},
            {
                "id": case["id"],
                "session_group": group,
                "turn_index": case["turn_index"],
                "category": case["category"],
                "query": case["query"],
                "scored": True,
                "request_kind": "message",
            },
        )
        if turn_meter is not None:
            record["timings"] = turn_meter.end_turn()
        records.append(record)
        status = "ERROR" if record["error"] else "OK"
        print(
            f"    {case['id']} 轮{case['turn_index']} {status} "
            f"{record['latency_ms']:.0f}ms answer={len(record['answer'])}字符 "
            f"refs={len(record['additional_info'])} interrupts={len(record['interrupts'])}"
        )
        # 当轮立即消费一次，确认响应不递归。不能把上轮的草稿编号借给下一道题。
        if not actionable_card(record, case.get("expect", {})):
            continue
        card = record["interrupts"][0]
        decision = {"action": "approve", "draft_id": card["draft_id"]}
        confirm = await send_request(
            client, headers, thread_id, {"decision": decision},
            {
                "id": f"{case['id']}-confirm", "parent_id": case["id"],
                "draft_id": card["draft_id"], "decision": "approve",
                "session_group": group, "turn_index": case["turn_index"],
                "category": "confirm", "query": "确认提交（自动决策轮）",
                "scored": False, "request_kind": "decision",
            },
        )
        records.append(confirm)
    return records


async def run_collect(args, benchmark_path: Path) -> int:
    import httpx
    from dotenv import dotenv_values

    env = {**dotenv_values(ROOT / "agentService" / ".env"), **os.environ}
    cases = select_cases(load_benchmark(benchmark_path), getattr(args, "case_ids", None))
    if any(case.get("fixture") for case in cases):
        raise ValueError("这些题目需要隔离账号和指定保单数据，不能使用共享账号采集。请使用隔离评测脚本。")
    groups: dict[str, list[dict]] = defaultdict(list)
    for case in cases:
        groups[case["session_group"]].append(case)
    group_names = list(dict.fromkeys(case["session_group"] for case in cases)) if args.case_ids else sorted(groups)
    if args.limit:
        group_names = group_names[: args.limit]

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    base_dir = _collection_root()
    out_dir = base_dir / f"e2e-multiturn-{stamp}-{git_output('rev-parse', '--short', 'HEAD') or 'unknown'}"
    out_dir.mkdir(parents=True, exist_ok=True)
    if (out_dir / "records.jsonl").exists():
        raise FileExistsError(f"运行目录已存在评测记录：{out_dir}")
    selected_benchmark = out_dir / "benchmark.jsonl"
    selected_benchmark.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )
    manifest = capture_manifest(selected_benchmark, env)

    async with httpx.AsyncClient(base_url=args.base_url, timeout=httpx.Timeout(30.0)) as client:
        login = await client.post(
            "/api/v1/auth/login",
            json={"account": args.account, "password": args.password},
        )
        login.raise_for_status()
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        print(f"已登录 {args.account}，采集 {len(group_names)} 个会话组，输出 {out_dir}")

        records: list[dict] = []
        for i, group in enumerate(group_names, 1):
            print(f"  [{i:02d}/{len(group_names)}] {group}（{len(groups[group])} 轮）")
            records.extend(await collect_session(client, headers, group, groups[group]))

    (out_dir / "records.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n", encoding="utf-8"
    )
    run_meta = {
        "collected_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        **manifest,
        "metric_version": METRIC_VERSION,
        "case_ids": [c["id"] for group in group_names for c in groups[group]],
        "base_url": args.base_url,
        "account": args.account,
        "chat_model": env.get("OLLAMA_MODEL" if env.get("CHAT_PROVIDER") == "ollama" else "DASHSCOPE_CHAT_MODEL"),
        "embedding_model": env.get("EMBEDDING_MODEL"),
        "reranker_model": env.get("RERANKER_MODEL"),
        "benchmark": benchmark_path.name,
        "records_sha256": file_hash(out_dir / "records.jsonl"),
        "session_count": len(group_names),
        "benchmark_turns": sum(len(groups[g]) for g in group_names),
        "total_records": len(records),
        "limit": args.limit,
    }
    (out_dir / "run.json").write_text(json.dumps(run_meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    scored = [r for r in records if r["scored"]]
    print(f"落盘完成：{out_dir / 'records.jsonl'}，基准轮 {len(scored)} 条，错误 {sum(1 for r in scored if r['error'])} 条")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="分组多轮端到端回答评测采集与重算")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--collect", action="store_true", help="真实后端 SSE 分组多轮采集（产生 API 成本）")
    group.add_argument("--score", action="store_true", help="从归档记录重算指标（无网可跑）")
    group.add_argument("--judge", action="store_true", help="对归档记录执行 LLM-as-a-Judge 离线打标（产生 API 成本）")
    group.add_argument("--self-check", action="store_true", help="合成样例验证计算路径")
    parser.add_argument("--write-report", action="store_true", help="--score 时额外写出正式报告")
    parser.add_argument("--run", help="指定 results/ 下的运行目录名")
    parser.add_argument("--benchmark", help="指定基准集 jsonl")
    parser.add_argument("--annotations", help="--score 指定标注文件，或 --judge 指定输出 jsonl")
    parser.add_argument("--judge-provider", help="--judge 指定评审模型通道（ollama / dashscope）")
    parser.add_argument("--compare-annotations", help="--judge 完成后与参考标注文件计算一致率")
    parser.add_argument("--no-resume", action="store_true", help="--judge 忽略已有结果从头重评")
    parser.add_argument("--limit", type=int, help="--collect 限制会话组数，或 --judge 限制打标轮数")
    parser.add_argument("--case-ids", nargs="+", help="--collect 时仅运行选定的题目 ID；顺序按此参数执行")
    parser.add_argument("--base-url", default="http://127.0.0.1:8001")
    parser.add_argument("--account", default="test")
    parser.add_argument("--password", default="test123")
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    if args.self_check:
        return run_self_check()
    run = None
    if args.score or args.judge:
        run = resolve_run_dir(args.run) if args.run else latest_run()
        if run is None or not (run / "records.jsonl").exists():
            print("未找到可重算或评审的运行记录，请先用 --collect 采集", file=sys.stderr)
            return 2
    benchmark_path = BENCHMARK_PATH
    if args.benchmark:
        benchmark_path = Path(args.benchmark)
    elif run and (run / "benchmark.jsonl").is_file():
        benchmark_path = run / "benchmark.jsonl"
    if not benchmark_path.exists():
        print(f"基准集不存在：{benchmark_path}", file=sys.stderr)
        return 2
    try:
        if args.collect:
            return asyncio.run(run_collect(args, benchmark_path))
        if args.judge:
            return run_judge(run, benchmark_path, args)
        annotations_path = Path(args.annotations) if args.annotations else None
        if annotations_path is not None:
            if not annotations_path.exists() and not annotations_path.is_absolute() and (ROOT / annotations_path).exists():
                annotations_path = ROOT / annotations_path
            if not annotations_path.is_file():
                print(f"标注文件不存在：{annotations_path}", file=sys.stderr)
                return 2
        return run_score(run, benchmark_path, args.write_report, annotations_path=annotations_path)
    except (ValueError, KeyError) as exc:
        print(f"评测数据有误，{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
