"""Architecture ablation: three model roles vs one, on real read-only tools.

    python scripts/evaluate_agent_ablation.py validate
    python scripts/evaluate_agent_ablation.py run --limit 2 --out ../output/evaluation/ablation-smoke-01
    python scripts/evaluate_agent_ablation.py run --out ../output/evaluation/ablation-01
    python scripts/evaluate_agent_ablation.py score --results <run.json> --out <new dir>
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env", override=False)

from langchain_core.messages import HumanMessage, ToolMessage

from app.agents.schemas import InsuranceAgentContext
from app.agents.specialists import _init_specialist
from app.core.config import settings
from app.evaluation.ablation import (
    AblationAnswer, ResearchFindings, ReviewChecks, SCHEMA_VERSION,
    build_report, render_markdown, validate_cases,
)

DEFAULT_DATASET = PROJECT_ROOT / "data/evaluation/agent_ablation.seed.jsonl"
CONSTRAINT_RULES = """硬性约束：
- items 的产品 ID 必须来自工具真实返回的候选产品，不得编造。
- 所有 item 的 annual_premium_budget 合计不得超过 constraints.max_annual_premium。
- item.category 必须落在 constraints.expected_categories 内（该列表为空时不限制）。
- 不得出现 constraints.forbidden_product_ids 里的产品。
- claims 的 source_id 必须是本轮工具实际返回的 ref 编号；quote 必须是该来源 content 中的连续逐字片段。
- 证据不足或需求信息缺失时 items 留空，并在 conditions 里写明需要补充什么。
- 用户给出的前提若与条款原文冲突，以原文为准，不得照抄错误前提。
输出要求（评分依据，必须遵守）：
- 证据充分时 items 至少 1 项，每个 item 至少对应 1 条 claim；items 和 claims 是必填字段，即使为空数组也要显式写出，只写 summary 视为未完成。
- 每条 claim 的 quote 从给定来源 content 中复制任意 15 字以上的连续原文片段，source_id 用该来源的 ref 编号。
- summary 只写简短结论，条款事实放进 claims。"""

RESEARCHER_PROMPT = """你是只读产品研究员。先用 query_candidate_products 查询候选产品，再对需要的产品用 query_product_clause 查条款原文。
每条 finding 填写 product_id、statement、source_id（工具返回的 ref 编号）和 quote（该来源 content 的连续逐字片段）。
不编造产品、条款或引用编号。""" + CONSTRAINT_RULES

REVIEWER_PROMPT = """你是独立复核员。输入里有用户需求和一组 findings。逐条核对：
quote 是否真的支持 statement、source_id 是否来自给定来源、product_id 是否与来源一致、是否遗漏否定或例外条件。
每条 finding 给一条 check（product_id、status 为 supported/unsupported/needs_info、reason）。
默认判 supported；只有当 quote 与 statement 明确矛盾、source_id 不在给定来源、或 product_id 与来源不一致时才判 unsupported。
decision：存在 unsupported 才 RETURN，否则 PASS；用户需求信息缺失才 NEED_USER。
不要替用户补事实，也不要新增未经核验的来源。"""

ADVISOR_PROMPT = """你是方案顾问。输入包含用户需求、已核验 findings、独立复核结果和本轮真实来源。
依据 findings 中复核未标为 unsupported 的条目组织方案，按 AblationAnswer 输出。
复核结论为 RETURN 时，排除被标 unsupported 的条目后仍要给方案；只有确实没有任何可用证据时才把 items 留空。
不要把 unsupported 的主张写进 claims。""" + CONSTRAINT_RULES

SINGLE_PROMPT = """你是保险顾问。用 query_candidate_products 查候选产品，用 query_product_clause 查条款原文，然后直接按 AblationAnswer 输出方案。
自行核对每条主张是否有原文引文支持。""" + CONSTRAINT_RULES

READONLY_TOOLS = {"query_candidate_products", "query_product_clause"}


def _write_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def _load_cases(path: Path) -> tuple[list[dict], str]:
    raw = path.read_bytes()
    rows = [json.loads(line) for line in raw.decode("utf-8-sig").splitlines() if line.strip()]
    return validate_cases(rows), hashlib.sha256(raw).hexdigest()


def _payload(case: dict, **extra) -> str:
    return json.dumps({
        "user_message": case["user_message"], "facts": case["facts"],
        "categories": case["categories"], "clause_topics": case["clause_topics"],
        "constraints": case["constraints"], **extra,
    }, ensure_ascii=False)


def _sources_from(messages: list) -> dict:
    sources: dict = {}
    for message in messages:
        if not isinstance(message, ToolMessage) or message.name != "query_product_clause":
            continue
        try:
            data = json.loads(message.content)
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict):
            for ref, source in data.items():
                if isinstance(source, dict) and source.get("content"):
                    sources[ref] = {
                        "content": source["content"],
                        "product_id": source.get("product_id"),
                        "clause_name": source.get("clause_name"),
                    }
    return sources


def _usage(messages: list) -> dict:
    input_tokens = output_tokens = model_calls = tool_calls = 0
    for message in messages:
        usage = getattr(message, "usage_metadata", None)
        if usage:
            input_tokens += usage.get("input_tokens") or 0
            output_tokens += usage.get("output_tokens") or 0
            model_calls += 1
        if isinstance(message, ToolMessage) and message.name in READONLY_TOOLS:
            tool_calls += 1
    return {"input_tokens": input_tokens, "output_tokens": output_tokens,
            "model_calls": model_calls, "tool_calls": tool_calls}


def _merge_usage(*parts: dict) -> dict:
    return {key: sum(part[key] for part in parts)
            for key in ("input_tokens", "output_tokens", "model_calls", "tool_calls")}


def _structured(result: dict):
    value = result.get("structured_response")
    return value.model_dump() if hasattr(value, "model_dump") else None


async def _invoke(agent, payload: str, timeout: float) -> tuple[dict, list]:
    result = await asyncio.wait_for(
        agent.ainvoke({"messages": [HumanMessage(content=payload)]},
                      context=InsuranceAgentContext(user_id=7)),
        timeout=timeout,
    )
    return result, result.get("messages", [])


async def _run_a(case: dict, agents: dict, timeout: float) -> dict:
    started = time.perf_counter()
    record: dict = {"case_id": case["id"], "group": "A", "status": "ok", "answer": None,
                    "sources": {}, "error": None, "review_decision": None,
                    "findings_count": 0, "checks_count": 0}
    messages_all: list = []
    try:
        result, messages = await _invoke(agents["researcher"], _payload(case), timeout)
        messages_all += messages
        findings = _structured(result) or {"findings": [], "notes": []}
        sources = _sources_from(messages)
        record["sources"] = sources
        record["findings_count"] = len(findings.get("findings", []))

        review_payload = _payload(case, findings=findings)
        review_result, review_messages = await _invoke(agents["reviewer"], review_payload, timeout)
        messages_all += review_messages
        review = _structured(review_result) or {"decision": "RETURN", "checks": []}
        record["review_decision"] = review.get("decision")
        record["checks_count"] = len(review.get("checks", []))
        record["sources"].update(_sources_from(review_messages))
        # A single inconsistent RETURN must not suppress every supported finding.
        statuses = {check.get("status") for check in review.get("checks", [])}
        review_for_advisor = {**review, "decision": (
            "RETURN" if "unsupported" in statuses else "PASS")}
        record["effective_review_decision"] = review_for_advisor["decision"]

        used_refs = {f.get("source_id") for f in findings.get("findings", [])}
        focused = {ref: src for ref, src in sources.items() if ref in used_refs}
        if not focused:
            focused = dict(list(sources.items())[:6])
        advisor_payload = _payload(case, findings=findings, review=review_for_advisor,
                                   sources=focused)
        advisor_result, advisor_messages = await _invoke(agents["advisor"], advisor_payload, timeout)
        messages_all += advisor_messages
        record["answer"] = _structured(advisor_result)
        if record["answer"] is None:
            record["status"] = "error"
            record["error"] = "advisor produced no structured response"
    except Exception as error:
        record["status"] = "error"
        record["error"] = f"{type(error).__name__}: {str(error)[:200]}"
    record.update(_merge_usage(_usage(messages_all)))
    record["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return record


async def _run_b(case: dict, agents: dict, timeout: float) -> dict:
    started = time.perf_counter()
    record: dict = {"case_id": case["id"], "group": "B", "status": "ok", "answer": None,
                    "sources": {}, "error": None, "review_decision": None,
                    "findings_count": None, "checks_count": None}
    messages: list = []
    try:
        result, messages = await _invoke(agents["single"], _payload(case), timeout)
        record["sources"] = _sources_from(messages)
        record["answer"] = _structured(result)
        if record["answer"] is None:
            record["status"] = "error"
            record["error"] = "single agent produced no structured response"
    except Exception as error:
        record["status"] = "error"
        record["error"] = f"{type(error).__name__}: {str(error)[:200]}"
    record.update(_merge_usage(_usage(messages)))
    record["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return record


async def _valid_product_ids() -> list[int]:
    import psycopg
    conn = await psycopg.AsyncConnection.connect(
        host=os.getenv("DB_HOST", "localhost"), port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME", "insurance"), user=os.getenv("DB_USER", "insurance"),
        password=os.getenv("DB_PASSWORD", "insurance123"))
    try:
        async with conn.cursor() as cur:
            await cur.execute("SELECT id FROM products ORDER BY id")
            return [row[0] for row in await cur.fetchall()]
    finally:
        await conn.close()


async def _run(args: argparse.Namespace, cases: list[dict], digest: str) -> int:
    from app.main import app

    args.out.mkdir(parents=True, exist_ok=False)
    groups = args.groups or ["A", "B"]
    subset = cases[:args.limit] if args.limit else cases
    # The production context guard is sized for the advisor's ReAct loop. This
    # ablation feeds full clause pages to both groups, so relax it uniformly
    # inside this independent process; the same values apply to A and B.
    relaxed = {"advisor_context_tokens": 200_000, "context_chars_per_token": 1.0}
    settings.llm.advisor_context_tokens = relaxed["advisor_context_tokens"]
    settings.llm.context_chars_per_token = relaxed["context_chars_per_token"]
    async with app.router.lifespan_context(app):
        product_ids = await _valid_product_ids()
        agents = {
            "researcher": _init_specialist(
                schema=ResearchFindings, prompt=RESEARCHER_PROMPT, name="ablation_researcher",
                provider=settings.llm.researcher_provider, resources=None),
            "reviewer": _init_specialist(
                schema=ReviewChecks, prompt=REVIEWER_PROMPT, name="ablation_reviewer",
                provider=settings.llm.reviewer_provider, resources=None),
            "advisor": _init_specialist(
                schema=AblationAnswer, prompt=ADVISOR_PROMPT, name="ablation_advisor",
                provider=settings.llm.advisor_provider, resources=None),
            "single": _init_specialist(
                schema=AblationAnswer, prompt=SINGLE_PROMPT, name="ablation_single",
                provider=settings.llm.advisor_provider, resources=None),
        }
        meta = {
            "created_at": datetime.now(timezone.utc).isoformat(),
            "dataset_sha256": digest, "case_count": len(subset), "groups": groups,
            "model": settings.llm.dashscope_chat_model,
            "provider": settings.llm.advisor_provider,
            "valid_product_ids": product_ids, "external_service_calls": True,
            "tool_call_limit": 12, "context_budget_override": relaxed,
        }
        bundle = {"schema_version": SCHEMA_VERSION, "benchmark_type": "three_agent_architecture_ablation",
                  "meta": meta, "records": []}
        _write_json(args.out / "run.json", bundle)
        for index, case in enumerate(subset):
            order = groups if index % 2 == 0 else list(reversed(groups))
            for group in order:
                record = (await _run_a(case, agents, args.timeout) if group == "A"
                          else await _run_b(case, agents, args.timeout))
                bundle["records"].append(record)
                _write_json(args.out / "run.json", bundle)
                print(f"{case['id']} {group}: {record['status']} "
                      f"model_calls={record['model_calls']} latency={record['latency_ms']}ms"
                      + (f" error={record['error']}" if record["error"] else ""), flush=True)
    report = build_report(bundle["records"], subset, meta)
    _write_json(args.out / "report.json", report)
    (args.out / "report.md").write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"report": str((args.out / "report.md").resolve()),
                      "records": len(bundle["records"])}, ensure_ascii=False))
    return 1 if any(rec["status"] != "ok" for rec in bundle["records"]) else 0


def _score(args: argparse.Namespace, cases: list[dict], digest: str) -> int:
    bundle = json.loads(args.results.read_text(encoding="utf-8-sig"))
    if (bundle.get("schema_version") != SCHEMA_VERSION
            or bundle.get("meta", {}).get("dataset_sha256") != digest):
        raise ValueError("results do not match this dataset version")
    meta = bundle["meta"]
    subset = cases[:meta["case_count"]]
    report = build_report(bundle["records"], subset, meta)
    args.out.mkdir(parents=True, exist_ok=False)
    _write_json(args.out / "report.json", report)
    (args.out / "report.md").write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"report": str((args.out / "report.md").resolve())}, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("validate", "run", "score"):
        sub = commands.add_parser(command)
        sub.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
        if command == "run":
            sub.add_argument("--out", type=Path, required=True)
            sub.add_argument("--limit", type=int)
            sub.add_argument("--groups", nargs="+", choices=["A", "B"])
            sub.add_argument("--timeout", type=float, default=180.0)
        elif command == "score":
            sub.add_argument("--out", type=Path, required=True)
            sub.add_argument("--results", type=Path, required=True)
    args = parser.parse_args()
    cases, digest = _load_cases(args.dataset)
    if args.command == "validate":
        print(json.dumps({"case_count": len(cases), "dataset_sha256": digest,
                          "traps": sum(case["trap"] is not None for case in cases)}, ensure_ascii=False))
        return 0
    if args.command == "run":
        return asyncio.run(_run(args, cases, digest))
    return _score(args, cases, digest)


if __name__ == "__main__":
    raise SystemExit(main())
