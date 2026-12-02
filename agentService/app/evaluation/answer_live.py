"""Live fixed-evidence generation adapter, imported only for an approved run."""

from __future__ import annotations

import asyncio
import json
from time import perf_counter

from .answer_benchmark import parse_model_response

SYSTEM_PROMPT = """你是保险条款问答评测中的回答模型。只能根据用户给出的固定证据回答，不得补充证据外事实。用简洁中文回答；涉及数字、条件、例外和否定时必须准确保留。必须只输出 JSON 对象，格式为：{\"answer\":\"回答\",\"citations\":[{\"evidence_id\":\"e1\",\"quote\":\"证据中的原文摘录\"}]}。引用摘录必须逐字来自对应证据。证据不足时明确说明不足并指出缺少什么，不得猜测。"""


def build_user_prompt(case):
    evidence = [
        {"evidence_id": item["id"], "physical_page": item.get("page"), "text": item["text"]}
        for item in case["evidence"]
    ]
    return json.dumps({
        "question": case["query"],
        "product_id": case["product_id"],
        "product_category": case.get("product_category"),
        "source_pdf": case["clause_name"],
        "evidence": evidence,
    }, ensure_ascii=False)


def _response_text(value):
    content = getattr(value, "content", None)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [item.get("text", "") for item in content if isinstance(item, dict)]
        return "".join(part for part in parts if isinstance(part, str))
    return None


def _provider_usage(value):
    usage = getattr(value, "usage_metadata", None)
    if not isinstance(usage, dict) or not usage:
        metadata = getattr(value, "response_metadata", None)
        usage = metadata.get("token_usage") if isinstance(metadata, dict) else None
    return dict(usage) if isinstance(usage, dict) and usage else None


async def generate_answers(cases, model, *, timeout, on_result=None):
    rows = []
    for case in cases:
        started = perf_counter()
        row = {
            "case_id": case["id"], "status": "error", "raw_response": None,
            "answer": None, "citations": [], "citation_issues": [],
            "latency_ms": 0.0, "usage": None, "usage_status": "missing", "error_type": None,
        }
        try:
            response = await asyncio.wait_for(model.ainvoke([
                ("system", SYSTEM_PROMPT), ("human", build_user_prompt(case)),
            ]), timeout=timeout)
            raw = _response_text(response)
            if raw is None:
                raw = ""
            parsed = parse_model_response(raw, case)
            row.update({
                "status": "ok", "raw_response": raw,
                "answer": parsed["answer"], "citations": parsed["citations"],
                "citation_issues": parsed["citation_issues"],
                "usage": _provider_usage(response),
            })
            row["usage_status"] = "available" if row["usage"] is not None else "missing"
        except Exception as error:
            # Provider error text may contain endpoint details or response bodies.
            row["error_type"] = type(error).__name__
        row["latency_ms"] = (perf_counter() - started) * 1000
        rows.append(row)
        if on_result is not None:
            on_result(row)
    return rows
