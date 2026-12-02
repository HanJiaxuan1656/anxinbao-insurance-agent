"""Pure offline validation and scoring for fixed-evidence answer runs."""

from __future__ import annotations

import json
import math
from datetime import date
from pathlib import Path

from .dataset import normalize_text, validate_case


RUBRIC_FIELDS = ("facts", "conditions", "required_citations")
SCORE_FIELDS = ("grounding", "citation", "conditions")


def _strings(value, field, *, allow_empty=False):
    if not isinstance(value, list) or (not value and not allow_empty):
        raise ValueError(f"{field} must be a {'possibly empty ' if allow_empty else 'non-empty '}list")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{field} items must be non-empty strings")
    if len(value) != len(set(value)):
        raise ValueError(f"{field} items must be unique")
    return value


def validate_answer_cases(cases):
    if not isinstance(cases, list) or not cases:
        raise ValueError("answer dataset must contain at least one case")
    identifiers = set()
    for item in cases:
        validate_case(item)
        case_id = item["id"]
        if case_id in identifiers:
            raise ValueError(f"duplicate case id: {case_id}")
        identifiers.add(case_id)
        rubric = item.get("answer_rubric")
        if not isinstance(rubric, dict) or set(rubric) != set(RUBRIC_FIELDS):
            raise ValueError("answer_rubric must contain exactly facts, conditions, and required_citations")
        _strings(rubric["facts"], "answer_rubric.facts")
        _strings(rubric["conditions"], "answer_rubric.conditions", allow_empty=True)
        citations = _strings(rubric["required_citations"], "answer_rubric.required_citations")
        available = {entry["id"] for entry in item["evidence"]}
        if not set(citations) <= available:
            raise ValueError("answer_rubric.required_citations references unknown evidence")
    return cases


def load_answer_cases(path, *, require_approved=False):
    cases = []
    for line_number, line in enumerate(Path(path).read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
            validate_answer_cases([parsed])
            cases.append(parsed)
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise ValueError(f"dataset line {line_number}: {error}") from error
    validate_answer_cases(cases)
    if require_approved:
        pending = [item["id"] for item in cases if item["review_status"] != "approved"]
        if pending:
            raise ValueError(f"{len(pending)} cases are pending 人工复核: {', '.join(pending)}")
    return cases


def parse_model_response(raw, case):
    if not isinstance(raw, str):
        return {"valid": False, "answer": None, "citations": [], "citation_issues": ["response_not_text"]}
    try:
        payload = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {"valid": False, "answer": None, "citations": [], "citation_issues": ["response_not_json"]}
    if not isinstance(payload, dict) or set(payload) != {"answer", "citations"}:
        return {"valid": False, "answer": None, "citations": [], "citation_issues": ["response_schema_invalid"]}
    answer, citations = payload["answer"], payload["citations"]
    if not isinstance(answer, str) or not answer.strip() or not isinstance(citations, list) or not citations:
        return {"valid": False, "answer": answer if isinstance(answer, str) else None,
                "citations": [], "citation_issues": ["answer_or_citations_missing"]}

    evidence = {item["id"]: normalize_text(item["text"]) for item in case["evidence"]}
    issues, normalized_citations, seen = [], [], set()
    for citation in citations:
        if not isinstance(citation, dict) or set(citation) != {"evidence_id", "quote"}:
            issues.append("citation_schema_invalid")
            continue
        evidence_id, quote = citation["evidence_id"], citation["quote"]
        if not isinstance(evidence_id, str) or not isinstance(quote, str) or not quote.strip():
            issues.append("citation_fields_invalid")
            continue
        if evidence_id not in evidence:
            issues.append(f"unknown_evidence_id:{evidence_id}")
            continue
        normalized_quote = normalize_text(quote)
        if not normalized_quote or normalized_quote not in evidence[evidence_id]:
            issues.append(f"quote_mismatch:{evidence_id}")
            continue
        key = (evidence_id, normalized_quote)
        if key in seen:
            issues.append(f"duplicate_citation:{evidence_id}")
            continue
        seen.add(key)
        normalized_citations.append({"evidence_id": evidence_id, "quote": quote})
    return {"valid": not issues, "answer": answer, "citations": normalized_citations,
            "citation_issues": issues}


def _review_date(value):
    if not isinstance(value, str):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def validate_review_rows(rows, cases):
    if not isinstance(rows, list):
        raise ValueError("reviews must be a list")
    case_ids = {item["id"] for item in cases}
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("case_id"), str):
            raise ValueError("each review must include a case_id")
        case_id = row["case_id"]
        if case_id not in case_ids:
            raise ValueError("review references an unknown case id")
        if case_id in seen:
            raise ValueError("duplicate review case id")
        seen.add(case_id)
        values = [row.get(field) for field in SCORE_FIELDS]
        for value in values:
            if value is not None and (type(value) is not int or value not in {0, 1, 2}):
                raise ValueError("human scores must be null or integer 0, 1, or 2")
        has_score = any(value is not None for value in values)
        if has_score:
            if not isinstance(row.get("reviewer"), str) or not row["reviewer"].strip():
                raise ValueError("scored review requires a real reviewer name")
            if not _review_date(row.get("reviewed_at")):
                raise ValueError("scored review requires a valid ISO reviewed_at date")
        if row.get("notes") is not None and not isinstance(row["notes"], str):
            raise ValueError("review notes must be text")
    return rows


def build_review_template(cases, rows):
    by_id = {row["case_id"]: row for row in rows}
    template = []
    for item in cases:
        result = by_id.get(item["id"], {})
        template.append({
            "case_id": item["id"],
            "query": item["query"],
            "answer_rubric": item["answer_rubric"],
            "raw_response": result.get("raw_response"),
            "answer": result.get("answer"),
            "citations": result.get("citations", []),
            "citation_issues": result.get("citation_issues", []),
            "grounding": None,
            "citation": None,
            "conditions": None,
            "reviewer": "",
            "reviewed_at": "",
            "notes": "",
        })
    return template


def validate_result_rows(cases, rows):
    if not isinstance(rows, list):
        raise ValueError("results must be a list")
    case_index = {item["id"]: item for item in cases}
    by_id = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("case_id") not in case_index:
            raise ValueError("result references an unknown case id")
        case_id = row["case_id"]
        if case_id in by_id:
            raise ValueError("duplicate result case id")
        if row.get("status") not in {"ok", "error"}:
            raise ValueError("result status must be ok or error")
        latency = row.get("latency_ms")
        if (isinstance(latency, bool) or not isinstance(latency, (int, float))
                or not math.isfinite(latency) or latency < 0):
            raise ValueError("result latency_ms must be nonnegative")
        if row["status"] == "error":
            if not isinstance(row.get("error_type"), str) or not row["error_type"].strip():
                raise ValueError("failed result requires error_type")
        elif (not isinstance(row.get("raw_response"), str)
              or (row.get("answer") is not None and not isinstance(row.get("answer"), str))
              or not isinstance(row.get("citations"), list)
              or not isinstance(row.get("citation_issues"), list)):
            raise ValueError("successful result is missing answer fields")
        usage = row.get("usage")
        if usage is not None and not isinstance(usage, dict):
            raise ValueError("usage must be a provider usage object or null")
        by_id[case_id] = row
    if set(by_id) != set(case_index):
        raise ValueError("result case IDs must exactly match the selected dataset cases")
    return by_id


def build_answer_report(cases, rows, reviews):
    validate_answer_cases(cases)
    results = validate_result_rows(cases, rows)
    validate_review_rows(reviews, cases)
    review_index = {row["case_id"]: row for row in reviews}
    details, reviewed_count, fully_correct_count = [], 0, 0
    error_count = sum(row["status"] == "error" for row in rows)
    citation_valid_count = 0
    for item in cases:
        generated = results[item["id"]]
        review = review_index.get(item["id"], {})
        values = [review.get(field) for field in SCORE_FIELDS]
        complete = all(value is not None for value in values)
        if complete and generated["status"] != "ok":
            raise ValueError("a generation-error case cannot receive a human answer score")
        passed = complete and all(value == 2 for value in values)
        reviewed_count += complete
        fully_correct_count += passed
        citation_valid = generated["status"] == "ok" and not generated["citation_issues"]
        citation_valid_count += citation_valid
        details.append({
            "case_id": item["id"],
            "category": item["category"],
            "status": generated["status"],
            "latency_ms": generated["latency_ms"],
            "usage": generated.get("usage"),
            "usage_status": generated.get("usage_status", "missing" if generated.get("usage") is None else "available"),
            "citation_structurally_valid": citation_valid,
            "citation_issues": generated.get("citation_issues", []),
            "human_scores": {field: review.get(field) for field in SCORE_FIELDS},
            "human_review_complete": complete,
            "fully_correct": bool(passed),
        })
    count = len(cases)
    return {
        "schema_version": 1,
        "benchmark_type": "fixed_evidence_answer",
        "case_count": count,
        "summary": {
            "case_count": count,
            "generation_error_count": error_count,
            "citation_structure_valid_count": citation_valid_count,
            "citation_structure_valid_rate": citation_valid_count / count,
            "reviewed_count": reviewed_count,
            "unreviewed_count": count - reviewed_count,
            "review_coverage_rate": reviewed_count / count,
            "fully_correct_count": fully_correct_count,
            "strict_accuracy": fully_correct_count / count,
            "reviewed_accuracy": fully_correct_count / reviewed_count if reviewed_count else None,
            "token_usage_available_count": sum(result.get("usage") is not None for result in rows),
        },
        "cases": details,
        "limitations": [
            "Fixed evidence is supplied directly; this report does not measure retrieval quality or production Agent task success.",
            "Citation checks verify evidence IDs and quoted text structure only, not semantic entailment or claim completeness.",
            "Only a complete human score in all three dimensions can count as correct; unreviewed and partially reviewed cases remain in the full accuracy denominator as not correct.",
            "Token usage is reported only when returned by the provider; no missing usage or monetary cost is inferred.",
        ],
    }


def render_answer_markdown(report):
    summary = report["summary"]
    lines = [
        "# 固定证据回答评测报告", "",
        "本报告使用人工审核过的问题和固定条款证据，测量百炼生成回答及引用表现。",
        "它不代表真实检索效果或完整 Agent 成功率。", "",
        f"样本：{summary['case_count']}；人工完整评分：{summary['reviewed_count']}；",
        f"复核覆盖率：{summary['review_coverage_rate']:.1%}；",
        f"严格正确率（未评分按未通过计）：{summary['strict_accuracy']:.1%}；",
        f"完整评分样本正确率：{'—' if summary['reviewed_accuracy'] is None else format(summary['reviewed_accuracy'], '.1%')}。", "",
        "| 题目 | 状态 | 引用结构有效 | 人工评分（事实/引用/条件） | 完全通过 | 延迟 ms | Usage |",
        "| --- | --- | --- | --- | --- | ---: | --- |",
    ]
    for item in report["cases"]:
        scores = item["human_scores"]
        score_text = "/".join("—" if scores[name] is None else str(scores[name])
                               for name in SCORE_FIELDS)
        usage = "未知" if item["usage"] is None else json.dumps(item["usage"], ensure_ascii=False)
        lines.append(
            f"| {item['case_id']} | {item['status']} | "
            f"{'是' if item['citation_structurally_valid'] else '否'} | {score_text} | "
            f"{'是' if item['fully_correct'] else '否'} | {item['latency_ms']:.2f} | {usage} |"
        )
    lines.extend(["", "## 解释", ""])
    lines.extend(f"- {text}" for text in report["limitations"])
    lines.extend([
        "- 人工评分范围：事实支持、引用准确/覆盖、重要条件与例外完整性，各 0–2 分；",
        "  只有三项均为 2 才记为完全正确。", "",
    ])
    return "\n".join(lines)
