"""分组多轮端到端回答评测：真实 SSE 采集 + 归档重算。

与 eval_rag.py 同构：--collect 落盘逐轮原始记录，--score 从归档记录重算指标，
两者共用 normalize / aggregate / render_report。--score 不需要网络或模型凭据。

采集按 session_group 组织：同组轮次共享 thread_id，因此「按上面的需求」这类
问法有真实上文。检测到 interrupt 事件时自动发送一次 approve 决策确认轮，
确认轮落盘但 scored=false，不计入指标分母。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_PATH = ROOT / "docs" / "evaluation" / "e2e-multiturn-30.jsonl"
RESULTS_DIR = ROOT / "docs" / "evaluation" / "results"
REPORT_PATH = ROOT / "docs" / "evaluation" / "e2e-multiturn-report.md"

CATEGORIES = (
    "clause_qa", "product_recommend", "pricing", "plan_confirm",
    "order", "claim", "handoff", "chitchat",
)


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def git_short_hash() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT, capture_output=True, text=True, check=True,
        )
        return out.stdout.strip()
    except Exception:
        return "unknown"


def load_benchmark(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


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


def has_citation(record: dict) -> bool:
    for item in record.get("additional_info", []):
        if isinstance(item, dict) and any(str(k).startswith("ref-") for k in item):
            return True
    return False


def interrupt_types(record: dict) -> list[str]:
    result = []
    for item in record.get("interrupts", []):
        if isinstance(item, dict):
            explicit = item.get("interrupt_type")
            if isinstance(explicit, str) and explicit:
                result.append(explicit)
            elif "ticket" in item:
                result.append("handoff_confirm")
            elif "claim" in item:
                result.append("claim_confirm")
            else:
                result.append("plan_confirm")
    return result


def load_annotations(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    return {
        (row := json.loads(line))["id"]: row
        for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    }


# ---------------------------------------------------------------------------
# 指标计算（collect 与 score 共用）
# ---------------------------------------------------------------------------

def aggregate(records: list[dict], benchmark: dict[str, dict], annotations: dict[str, dict]) -> dict:
    scored = [r for r in records if r.get("scored", True)]
    confirms = [r for r in records if not r.get("scored", True)]
    total = len(scored)
    errors = sum(1 for r in scored if r.get("error"))
    empty = sum(1 for r in scored if not r.get("answer") and not r.get("error"))

    citation_needed = [r for r in scored if benchmark.get(r["id"], {}).get("expect", {}).get("citation_required")]
    citation_hit = [r for r in citation_needed if has_citation(r)]
    interrupt_needed = [r for r in scored if benchmark.get(r["id"], {}).get("expect", {}).get("interrupt_type")]
    interrupt_hit = [
        r for r in interrupt_needed
        if benchmark[r["id"]]["expect"]["interrupt_type"] in interrupt_types(r)
    ]

    labeled = [a for a in annotations.values() if isinstance(a.get("answer_correct"), str)]
    correct = sum(1 for a in labeled if a["answer_correct"] == "correct")
    partial_or_better = sum(1 for a in labeled if a["answer_correct"] in ("correct", "partial"))
    entailed = [a for a in annotations.values() if a.get("citation_entailment") in ("supported", "partial", "unsupported")]
    supported = sum(1 for a in entailed if a["citation_entailment"] == "supported")
    task = [a for a in annotations.values() if isinstance(a.get("task_success"), bool)]
    task_ok = sum(1 for a in task if a["task_success"])

    by_category = {}
    for category in CATEGORIES:
        subset = [r for r in scored if r.get("category") == category]
        if not subset:
            continue
        need = [r for r in subset if benchmark.get(r["id"], {}).get("expect", {}).get("citation_required")]
        by_category[category] = {
            "count": len(subset),
            "errors": sum(1 for r in subset if r.get("error")),
            "citation_coverage": rate(sum(1 for r in need if has_citation(r)), len(need)),
            "interrupt_rounds": sum(len(interrupt_types(r)) for r in subset),
            "latency_p50_ms": percentile(
                [r["latency_ms"] for r in subset if r.get("latency_ms") is not None], 0.5
            ),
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

    latencies = [r["latency_ms"] for r in scored if r.get("latency_ms") is not None]
    return {
        "total": total,
        "errors": errors,
        "empty_answers": empty,
        "session_count": len(by_session),
        "confirm_rounds": len(confirms),
        "confirm_errors": sum(1 for r in confirms if r.get("error")),
        "citation_coverage": rate(len(citation_hit), len(citation_needed)),
        "interrupt_match_rate": rate(len(interrupt_hit), len(interrupt_needed)),
        "answer_accuracy": rate(correct, len(labeled)) if labeled else None,
        "answer_partial_or_better": rate(partial_or_better, len(labeled)) if labeled else None,
        "citation_entailment_rate": rate(supported, len(entailed)) if entailed else None,
        "task_success_rate": rate(task_ok, len(task)) if task else None,
        "annotation_count": len(annotations),
        "annotation_sources": dict(
            (k, sum(1 for a in annotations.values() if a.get("annotator") == k))
            for k in {a.get("annotator") for a in annotations.values()}
        ),
        "latency_ms": {
            "p50": percentile(latencies, 0.5),
            "p95": percentile(latencies, 0.95),
            "max": max(latencies) if latencies else 0.0,
        },
        "by_category": by_category,
        "by_session": dict(by_session),
    }


def render_report(agg: dict, *, note: str = "") -> str:
    lines = [
        "# 分组多轮端到端回答评测报告",
        "",
        "## 结论",
        "",
        f"- 基准轮 {agg['total']} 条，分布于 {agg['session_count']} 个会话组；错误 {agg['errors']} 条，空回答 {agg['empty_answers']} 条。",
        f"- 自动确认轮 {agg['confirm_rounds']} 条（不计入指标分母），错误 {agg['confirm_errors']} 条。",
        f"- 答案正确率：{fmt_rate(agg['answer_accuracy'])}；correct 或 partial：{fmt_rate(agg['answer_partial_or_better'])}。",
        f"- 引用蕴含支持率：{fmt_rate(agg['citation_entailment_rate'])}。",
        f"- 任务成功率：{fmt_rate(agg['task_success_rate'])}。",
        f"- 引用角标覆盖率：{fmt_rate(agg['citation_coverage'])}。",
        f"- 中断类型匹配率：{fmt_rate(agg['interrupt_match_rate'])}。",
        f"- 延迟 p50 / p95 / max：{agg['latency_ms']['p50']:.2f} / {agg['latency_ms']['p95']:.2f} / {agg['latency_ms']['max']:.2f} ms。",
        "",
        "## 标注状态",
        "",
        f"标注条数 {agg['annotation_count']}，标注主体 {json.dumps(agg['annotation_sources'], ensure_ascii=False)}。",
        "答案正确性、引用蕴含与任务成功率由标注文件给出，脚本不猜测；未标注时相应指标写为「无适用样本」。",
        "标注判据为基准集的 `expect.expected_behavior`，即该轮在系统设计中应呈现的行为；"
        "按提示词阶段与工具契约做出的追问、阶段停留、能力边界声明属于预期行为，不计为失败。",
        "",
        "## 分类明细",
        "",
        "| 分类 | 轮数 | 错误 | 引用角标覆盖率 | 中断事件数 | 延迟 p50 (ms) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for category, item in agg["by_category"].items():
        lines.append(
            f"| {category} | {item['count']} | {item['errors']} | "
            f"{fmt_rate(item['citation_coverage'])} | {item['interrupt_rounds']} | "
            f"{item['latency_p50_ms']:.2f} |"
        )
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
        "## 口径",
        "",
        "- 采集按 `session_group` 组织，同组轮次共享 `thread_id`，依赖上文的问法具备真实上下文。",
        "- 检测到 `interrupt` 事件时自动发送一次 `approve` 决策确认轮；确认轮落盘但 `scored=false`，不计入任何指标分母。",
        "- 引用角标覆盖率：分母为 `expect.citation_required = true` 的轮次，分子为 `additional_info` 事件中含 `ref-` 编号的轮次。",
        "- 中断类型匹配率：分母为声明 `expect.interrupt_type` 的轮次，分子为采集到的 `interrupt` 事件携带相同类型的轮次。",
        "- 延迟：单次 `POST /api/v1/chat` 从发起到 `done` 事件的墙钟时间，含模型调用、工具执行与 SSE 传输，不含会话创建与客户端初始化。",
        "- 30 轮为小样本，覆盖 8 类意图；检索命中不等于回答正确，本报告不承诺生产质量。",
    ]
    if note:
        lines += ["", "## 本次运行口径说明", "", note]
    return "\n".join(lines) + "\n"


def build_note(run: Path) -> str:
    path = run / "notes.md"
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8").strip()
    return text.split("## 本次运行发现与口径局限", 1)[-1].strip() if text.startswith("##") else text


def latest_run() -> Path | None:
    candidates = sorted(
        (d for d in RESULTS_DIR.glob("e2e-multiturn-*") if d.is_dir() and (d / "records.jsonl").exists()),
        key=lambda d: d.name,
    )
    return candidates[-1] if candidates else None


def run_score(run: Path, benchmark_path: Path, write_report: bool) -> int:
    records = [json.loads(l) for l in (run / "records.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    benchmark = {c["id"]: c for c in load_benchmark(benchmark_path)}
    annotations = load_annotations(run / "annotations.jsonl")
    agg = aggregate(records, benchmark, annotations)
    report = render_report(agg, note=build_note(run))
    (run / "report.json").write_text(json.dumps(agg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (run / "report.md").write_text(report, encoding="utf-8")
    if write_report:
        REPORT_PATH.write_text(report, encoding="utf-8")
        print(f"正式报告已写入 {REPORT_PATH}")
    print(f"重算完成：{run.name}")
    print(f"  基准轮 {agg['total']} / 会话组 {agg['session_count']} / 确认轮 {agg['confirm_rounds']} / 错误 {agg['errors']}")
    print(f"  答案正确率 {fmt_rate(agg['answer_accuracy'])} / 任务成功率 {fmt_rate(agg['task_success_rate'])}")
    print(f"  引用蕴含 {fmt_rate(agg['citation_entailment_rate'])} / 引用角标 {fmt_rate(agg['citation_coverage'])}")
    print(f"  中断匹配率 {fmt_rate(agg['interrupt_match_rate'])} / 延迟 p50 {agg['latency_ms']['p50']:.2f} ms")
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
        {"id": "mt-002-confirm", "session_group": "g1", "turn_index": 3, "category": "confirm",
         "answer": "已保存", "additional_info": [], "interrupts": [], "error": None,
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
                    answer_parts.append(data)
                elif name == "additional_info" and isinstance(data, dict):
                    additional.append(data)
                elif name == "interrupt":
                    interrupts.append(data if isinstance(data, dict) else {"raw": data})
                elif name == "error":
                    errors.append(data if isinstance(data, dict) else {"message": str(data)})
                elif name == "done":
                    break
    except Exception as exc:
        errors.append({"message": f"{type(exc).__name__}: {exc}"})
    latency_ms = (time.perf_counter() - start) * 1000
    return {
        **meta,
        "thread_id": thread_id,
        "answer": "".join(answer_parts),
        "additional_info": additional,
        "interrupts": interrupts,
        "error": errors[0] if errors else None,
        "latency_ms": round(latency_ms, 2),
        "event_count": event_count,
        "message_count": len(answer_parts),
    }


async def collect_session(client, headers: dict, group: str, cases: list[dict]) -> list[dict]:
    created = await client.post(
        "/api/v1/chat-threads",
        json={"title": f"eval-{group}"},
        headers=headers,
    )
    created.raise_for_status()
    thread_id = created.json()["id"]
    records: list[dict] = []
    pending: dict | None = None

    for case in cases:
        if pending is not None:
            decision = {"action": "approve"}
            if pending.get("draft_id") is not None:
                decision["draft_id"] = pending["draft_id"]
            confirm = await send_request(
                client, headers, thread_id, {"decision": decision},
                {
                    "id": f"{case['id']}-confirm",
                    "session_group": group,
                    "turn_index": case["turn_index"],
                    "category": "confirm",
                    "query": "确认提交（自动决策轮）",
                    "scored": False,
                    "request_kind": "decision",
                },
            )
            records.append(confirm)
            pending = None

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
        records.append(record)
        if record["interrupts"]:
            pending = record["interrupts"][0]
        status = "ERROR" if record["error"] else "OK"
        print(
            f"    {case['id']} 轮{case['turn_index']} {status} "
            f"{record['latency_ms']:.0f}ms answer={len(record['answer'])}字符 "
            f"refs={len(record['additional_info'])} interrupts={len(record['interrupts'])}"
        )
    return records


async def run_collect(args, benchmark_path: Path) -> int:
    import httpx
    from dotenv import dotenv_values

    env = dotenv_values(ROOT / "agentService" / ".env")
    cases = load_benchmark(benchmark_path)
    groups: dict[str, list[dict]] = defaultdict(list)
    for case in cases:
        groups[case["session_group"]].append(case)
    group_names = sorted(groups)
    if args.limit:
        group_names = group_names[: args.limit]

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = RESULTS_DIR / f"e2e-multiturn-{stamp}-{git_short_hash()}"
    out_dir.mkdir(parents=True, exist_ok=True)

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
        "git_short_hash": git_short_hash(),
        "base_url": args.base_url,
        "account": args.account,
        "chat_model": env.get("DASHSCOPE_CHAT_MODEL"),
        "embedding_model": env.get("EMBEDDING_MODEL"),
        "reranker_model": env.get("RERANKER_MODEL"),
        "benchmark": benchmark_path.name,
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
    group.add_argument("--self-check", action="store_true", help="合成样例验证计算路径")
    parser.add_argument("--write-report", action="store_true", help="--score 时额外写出正式报告")
    parser.add_argument("--run", help="指定 results/ 下的运行目录名")
    parser.add_argument("--benchmark", help="指定基准集 jsonl")
    parser.add_argument("--limit", type=int, help="--collect 时限制会话组数")
    parser.add_argument("--base-url", default="http://127.0.0.1:8001")
    parser.add_argument("--account", default="test")
    parser.add_argument("--password", default="test123")
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    if args.self_check:
        return run_self_check()
    benchmark_path = Path(args.benchmark) if args.benchmark else BENCHMARK_PATH
    if not benchmark_path.exists():
        print(f"基准集不存在：{benchmark_path}", file=sys.stderr)
        return 2
    if args.collect:
        return asyncio.run(run_collect(args, benchmark_path))
    run = (RESULTS_DIR / args.run) if args.run else latest_run()
    if run is None or not (run / "records.jsonl").exists():
        print("未找到可重算的运行记录，请先用 --collect 采集", file=sys.stderr)
        return 2
    return run_score(run, benchmark_path, args.write_report)


if __name__ == "__main__":
    raise SystemExit(main())
