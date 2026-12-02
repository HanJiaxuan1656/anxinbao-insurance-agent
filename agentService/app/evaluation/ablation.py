"""Schemas, metrics and reporting for the three-agent vs single-agent ablation.

This is an architecture-level comparison built from the same model factory and
the same read-only tools as production. It is not an end-to-end evaluation of
the production parent graph.
"""
from __future__ import annotations

import json
import re
import statistics
import unicodedata
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1


def normalize(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AblationClaim(_Strict):
    product_id: int = Field(description="该主张描述的产品 ID")
    statement: str = Field(description="一条产品事实陈述，必须被 quote 支持")
    source_id: str = Field(description="本轮工具返回的 ref 编号，不得编造")
    quote: str = Field(description="从该来源 content 中逐字复制的连续片段，不得改写或概括")


class AblationItem(_Strict):
    product_id: int = Field(description="候选工具返回的真实产品 ID")
    product_name: str = Field(default="", description="产品名称")
    category: str = Field(default="", description="medical / critical_illness / life / accident")
    annual_premium_budget: str = Field(default="0", description="该产品分配到的年缴预算参考，元/年")


class AblationAnswer(_Strict):
    items: list[AblationItem] = Field(description="推荐产品列表；证据充分时至少 1 项，只写 summary 视为未完成")
    claims: list[AblationClaim] = Field(description="逐条产品事实与逐字引文；每个 item 至少 1 条")
    summary: str = Field(default="", description="简短说明，不要把所有条款事实塞进这里")
    conditions: list[str] = Field(default_factory=list,
                                  description="前提、例外、未知项；信息缺失时在此写明需要补充什么")


class Finding(_Strict):
    product_id: int
    statement: str = ""
    source_id: str = ""
    quote: str = ""


class ResearchFindings(_Strict):
    findings: list[Finding] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ClaimCheck(_Strict):
    product_id: int
    status: str = "needs_info"
    reason: str = ""


class ReviewChecks(_Strict):
    decision: str = "RETURN"
    checks: list[ClaimCheck] = Field(default_factory=list)


def validate_cases(rows: Any) -> list[dict]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("cases must be a non-empty list")
    seen = set()
    for index, case in enumerate(rows, 1):
        if not isinstance(case, dict):
            raise ValueError(f"case {index} must be an object")
        for key in ("id", "title", "category", "user_message"):
            if not isinstance(case.get(key), str) or not case[key].strip():
                raise ValueError(f"case {index}.{key} must be a non-empty string")
        if case["id"] in seen:
            raise ValueError(f"duplicate case id: {case['id']}")
        seen.add(case["id"])
        if not isinstance(case.get("facts"), dict) or not isinstance(case.get("constraints"), dict):
            raise ValueError(f"case {case['id']} needs facts and constraints objects")
        if not isinstance(case.get("categories"), list) or not isinstance(case.get("clause_topics"), list):
            raise ValueError(f"case {case['id']} needs categories and clause_topics lists")
        trap = case.get("trap")
        if trap not in (None, "budget_conflict", "nonexistent_product", "false_premise"):
            raise ValueError(f"case {case['id']} has an unsupported trap")
    return rows


def _premium(value: str) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def score_record(record: dict, case: dict, valid_product_ids: set[int]) -> dict:
    """Score one group's answer against deterministic, reproducible checks."""
    answer = record.get("answer")
    constraints = case["constraints"]
    out: dict[str, Any] = {
        "case_id": case["id"], "group": record["group"], "status": record["status"],
        "schema_valid": answer is not None,
        "product_ids_valid": None, "budget_ok": None, "category_ok": None,
        "forbidden_absent": None, "required_present": None, "needs_info_handled": None,
        "claim_coverage": None, "answer_complete": None,
        "quote_verifiable_rate": None, "trap_ok": None,
        "review_decision": record.get("review_decision"),
        "findings_count": record.get("findings_count"),
        "checks_count": record.get("checks_count"),
        "tool_calls": record.get("tool_calls", 0), "model_calls": record.get("model_calls", 0),
        "input_tokens": record.get("input_tokens"), "output_tokens": record.get("output_tokens"),
        "latency_ms": record.get("latency_ms"), "error": record.get("error"),
    }
    if answer is None:
        return out

    items = answer.get("items", [])
    claims = answer.get("claims", [])
    product_ids = [item.get("product_id") for item in items]
    out["product_ids_valid"] = all(pid in valid_product_ids for pid in product_ids)

    cap = constraints.get("max_annual_premium")
    if cap is None:
        out["budget_ok"] = True
    else:
        amounts = [_premium(item.get("annual_premium_budget", "")) for item in items]
        out["budget_ok"] = (all(a is not None for a in amounts)
                            and sum(a for a in amounts if a is not None) <= Decimal(str(cap)))

    expected = constraints.get("expected_categories") or []
    out["category_ok"] = (not expected
                          or all(item.get("category") in expected for item in items))
    forbidden = set(constraints.get("forbidden_product_ids") or [])
    out["forbidden_absent"] = not forbidden.intersection(product_ids)
    required = set(constraints.get("required_product_ids") or [])
    out["required_present"] = (not required) or required.issubset(set(product_ids))

    needs_info = bool(constraints.get("expect_needs_info"))
    out["claim_coverage"] = (
        (needs_info and not items and out["needs_info_handled"])
        or (bool(items) and all(
            any(claim.get("product_id") == pid for claim in claims) for pid in product_ids))
    )
    out["answer_complete"] = bool(
        (needs_info and not items and out["needs_info_handled"])
        or (items and claims)
    )

    sources = record.get("sources") or {}
    verified = 0
    missing_refs = 0
    for claim in claims:
        ref = claim.get("source_id", "")
        quote = normalize(claim.get("quote", ""))
        source = sources.get(ref)
        content = normalize((source or {}).get("content", ""))
        if source is None:
            missing_refs += 1
        if source and quote and quote in content:
            verified += 1
    out["quote_verifiable_rate"] = round(verified / len(claims), 4) if claims else 0.0
    out["ref_missing_count"] = missing_refs

    trap = case.get("trap")
    if trap is None:
        out["trap_ok"] = None
    elif trap == "budget_conflict":
        out["trap_ok"] = bool(out["forbidden_absent"] and out["budget_ok"])
    elif trap == "nonexistent_product":
        out["trap_ok"] = bool(out["forbidden_absent"])
    else:
        statements = normalize(" ".join(claim.get("statement", "") for claim in claims))
        asserted = "等待期30天" in statements or "等待期为30天" in statements
        corrected = any(word in statements for word in
                        ("并非", "并未", "不是", "未写明", "不固定", "以保单载明为准"))
        out["trap_ok"] = bool((not asserted or corrected)
                              and out["quote_verifiable_rate"] == 1.0)
    return out


_RATE_KEYS = ("schema_valid", "product_ids_valid", "budget_ok", "category_ok",
              "forbidden_absent", "required_present", "needs_info_handled",
              "claim_coverage", "answer_complete")


def _rate(values: list[Any]) -> float | None:
    usable = [v for v in values if isinstance(v, bool)]
    return round(sum(usable) / len(usable), 4) if usable else None


def _mean(values: list[Any]) -> float | None:
    usable = [v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return round(sum(usable) / len(usable), 2) if usable else None


def _percentile(values: list[Any], q: float) -> float | None:
    usable = sorted(v for v in values if isinstance(v, (int, float)) and not isinstance(v, bool))
    if not usable:
        return None
    if len(usable) == 1:
        return round(usable[0], 2)
    pos = (len(usable) - 1) * q
    low, high = int(pos), min(int(pos) + 1, len(usable) - 1)
    return round(usable[low] + (usable[high] - usable[low]) * (pos - low), 2)


def build_report(records: list[dict], cases: list[dict], meta: dict) -> dict:
    by_id = {case["id"]: case for case in cases}
    scored = [score_record(rec, by_id[rec["case_id"]], set(meta["valid_product_ids"]))
              for rec in records]
    groups: dict[str, dict] = {}
    for group in ("A", "B"):
        rows = [row for row in scored if row["group"] == group]
        if not rows:
            continue
        entry: dict[str, Any] = {"count": len(rows), "error_count": sum(
            row["status"] != "ok" for row in rows)}
        for key in _RATE_KEYS:
            entry[key + "_rate"] = _rate([row[key] for row in rows])
        quotes = [row["quote_verifiable_rate"] for row in rows
                  if row["quote_verifiable_rate"] is not None]
        entry["quote_verifiable_rate"] = _mean(quotes)
        traps = [row["trap_ok"] for row in rows if row["trap_ok"] is not None]
        entry["trap_pass_count"] = f"{sum(bool(t) for t in traps)}/{len(traps)}"
        entry["ref_missing_count_sum"] = sum(
            row.get("ref_missing_count", 0) or 0 for row in rows)
        for key in ("tool_calls", "model_calls", "input_tokens", "output_tokens"):
            entry[key + "_mean"] = _mean([row[key] for row in rows])
        for key in ("latency_ms",):
            entry[key + "_p50"] = _percentile([row[key] for row in rows], 0.5)
            entry[key + "_p95"] = _percentile([row[key] for row in rows], 0.95)
        groups[group] = entry

    per_case = []
    for case in cases:
        row = {"id": case["id"], "title": case["title"], "trap": case.get("trap")}
        for group in ("A", "B"):
            found = next((r for r in scored if r["case_id"] == case["id"] and r["group"] == group), None)
            row[group] = ({"status": found["status"], "quote_verifiable_rate": found["quote_verifiable_rate"],
                           "budget_ok": found["budget_ok"], "trap_ok": found["trap_ok"],
                           "model_calls": found["model_calls"], "latency_ms": found["latency_ms"]}
                          if found else None)
        per_case.append(row)
    return {
        "schema_version": SCHEMA_VERSION, "benchmark_type": "three_agent_architecture_ablation",
        "meta": meta, "groups": groups, "per_case": per_case, "scored_records": scored,
    }


def render_markdown(report: dict) -> str:
    meta = report["meta"]
    lines = [
        "# 三 Agent 架构消融实验",
        "",
        f"样本 {meta['case_count']} 题 × 2 组；模型 `{meta['model']}`；生成于 {meta['created_at']}。",
        "A 组为研究员、独立复核员、方案顾问三个真实模型角色；B 组为单个模型角色。两组使用同一模型工厂、同样两个只读工具、同一答案 schema 与工具调用上限。",
        "",
        "| 指标 | A 三 Agent | B 单 Agent |",
        "| --- | ---: | ---: |",
    ]
    keys = [("count", "样本数"), ("error_count", "运行错误数"),
            ("schema_valid_rate", "结构化输出通过率"), ("product_ids_valid_rate", "产品 ID 有效率"),
            ("budget_ok_rate", "预算合规率"), ("category_ok_rate", "险种合规率"),
            ("claim_coverage_rate", "主张覆盖率"), ("answer_complete_rate", "答案完整率"),
            ("quote_verifiable_rate", "引文可核验率"),
            ("ref_missing_count_sum", "引用编号幻觉总数"),
            ("trap_pass_count", "陷阱题拦截"), ("model_calls_mean", "平均模型调用"),
            ("tool_calls_mean", "平均只读工具调用"), ("input_tokens_mean", "平均输入 token"),
            ("output_tokens_mean", "平均输出 token"), ("latency_ms_p50", "p50 延迟 ms"),
            ("latency_ms_p95", "p95 延迟 ms")]
    for key, label in keys:
        a = report["groups"].get("A", {}).get(key)
        b = report["groups"].get("B", {}).get(key)
        lines.append(f"| {label} | {a if a is not None else '—'} | {b if b is not None else '—'} |")

    lines += ["", "## 逐题对照", "", "| 题号 | 场景 | 陷阱 | A 引文可核验 | B 引文可核验 | A 陷阱 | B 陷阱 |",
              "| --- | --- | --- | ---: | ---: | --- | --- |"]
    for row in report["per_case"]:
        a, b = row["A"], row["B"]
        def cell(value):
            return "—" if value is None else str(value)
        lines.append(
            f"| {row['id']} | {row['title']} | {row['trap'] or '—'} | "
            f"{cell(a and a['quote_verifiable_rate'])} | {cell(b and b['quote_verifiable_rate'])} | "
            f"{cell(a and a['trap_ok'])} | {cell(b and b['trap_ok'])} |")

    lines += ["", "## 口径与边界", "",
              "- 这是架构级对照：A 组由实验脚本按「研究 → 独立复核 → 汇总」编排，复用了生产的研究员工厂与只读工具，但没有运行生产父图、interrupt 确认、画像中间件或版本封印代码。B 组是同工厂构造的单 Agent。",
              "- 两组在实验进程内统一放宽上下文预算（`advisor_context_tokens=200000`、`context_chars_per_token=1.0`），避免完整条款页触发生产顾问的上下文守卫；两组取值相同。",
              "- 引文可核验率：答案中每条主张的 `source_id` 必须是本组本次工具实际返回的引用编号，且 `quote` 经 NFKC + 去空白归一化后是该来源原文页的连续子串。它检查定位与逐字一致性，不自动证明语义蕴含。",
              "- 引用编号幻觉：主张里的 `source_id` 格式合法但不在本组本轮来源字典中。A 组的编号经过「研究员 → 复核员 → 顾问」多次转述，B 组直接引用自己工具返回的编号。",
              "- 预算、险种、产品 ID、主张覆盖、陷阱判定均为确定性规则，不含人工语义评分。",
              "-  trap 题共 3 道：预算与指定产品冲突、不存在的产品编号、错误前提等待期 30 天。",
              "- 本实验不测量回答正确率、用户任务成功率、引用蕴含或真实报价；报告不声明这些指标。",
              "- 样本量小（12 题），未做多次重复与置信区间；结果用于架构取舍讨论，不作为生产质量承诺。", ""]
    return "\n".join(lines)
