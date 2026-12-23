"""校验归档题库。使用 --live 时在独立进程和本机临时 schema 内复测整组对话。"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import secrets
import sys
import uuid
from collections import Counter, defaultdict
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path

if __package__:
    from . import eval_e2e as ev
    from .e2e_checks import RECEIPTS
else:
    import eval_e2e as ev
    from e2e_checks import RECEIPTS

SERVICE = ev.ROOT / "agentService"
BASELINE = ev.RESULTS_DIR / "e2e-multiturn-20261214-150518-pooled"
POLICY = "one_active_policy_product_4"
EMPTY_TABLES = ("users chat_threads claims human_handoff_tickets agent_audit_logs insurance_plans "
                "insurance_plan_items insurance_plan_confirmations policies orders premium_quotes").split()
CATALOG = ("products product_underwriting_rules rag_ingestion_manifest parent_chunks product_pricing_bindings product_pricing_schemas "
           "insurer_api_adapters rate_plans rate_table_files rate_table_items").split()


def seed_policy(cases: list[dict]) -> bool:
    fixtures = {c.get("fixture", POLICY) for c in cases if c["category"] == "claim"}
    if len(fixtures) > 1 or not fixtures <= {POLICY, "no_policy"}:
        raise ValueError("同一会话的测试保单配置冲突或未知")
    return POLICY in fixtures


def select_groups(cases: list[dict], names: list[str] | None = None) -> dict[str, list[dict]]:
    ev.index_rows(cases, "基准集")
    groups = defaultdict(list)
    for case in cases:
        group = groups[case["session_group"]]
        if case["turn_index"] != len(group) + 1:
            raise ValueError(f"{case['id']} 的会话轮次不连续")
        group.append(case)
    for rows in groups.values():
        seed_policy(rows)
    if names is None:
        return dict(groups)
    if len(set(names)) != len(names) or set(names) - groups.keys():
        raise ValueError("会话组名称重复或不存在")
    return {name: groups[name] for name in names}


def validate_evidence(cases: list[dict]) -> None:
    """核对扩展题的产品、Markdown 章节、文件指纹及必要事实。原题仍引用旧 RAG 证据集。"""
    kb = (SERVICE / "data" / "kb").resolve()
    for case in cases:
        if not case["id"].startswith("ext-"):
            continue
        expect, evidence = case["expect"], case["evidence"]
        pids = {case["product_id"]} if case.get("product_id") else set(expect.get("required_product_ids", []))
        if {e["product_id"] for e in evidence} != pids or bool(evidence) != expect["citation_required"]:
            raise ValueError(f"{case['id']} 的产品和证据不匹配")
        for e in evidence:
            source = (kb / e["clause_name"]).resolve()
            if (source.parent != kb or source.suffix != ".md" or not source.is_file()
                    or ev.file_hash(source) != e["source_sha256"]
                    or (case.get("clause_name") and case["clause_name"] != source.name)):
                raise ValueError(f"{case['id']} 的证据文件与归档不符")
            _, anchor, section = source.read_text(encoding="utf8").partition(f"### {e['section']}\n")
            if not anchor or not e["text"].strip() or e["text"] not in section.split("\n#", 1)[0]:
                raise ValueError(f"{case['id']} 的证据无法定位到指定章节")
        for fact in expect["facts"]:
            if not any(ev._fact_matches(fact, e["text"]) for e in evidence):
                raise ValueError(f"{case['id']} 的必要事实缺少证据")


def load_groups(batch: int | None = None, names: list[str] | None = None) -> dict[str, list[dict]]:
    meta = json.loads((BASELINE / "run.json").read_text(encoding="utf8"))
    path = BASELINE / "benchmark.jsonl"
    if ev.file_hash(path) != meta["benchmark_sha256"]:
        raise ValueError("评测题库指纹不匹配")
    cases = ev.load_benchmark(path)
    if batch is not None:
        source = meta["batches"][batch - 1]
        ids = [key for key in source["case_ids"] if key not in source["excluded_from_primary"]]
        cases = ev.select_cases(cases, ids)
    groups = select_groups(cases, names)
    validate_evidence([c for rows in groups.values() for c in rows])
    return groups


def check_owner(schema: str, active: str, owner: tuple | None, nonce: str) -> None:
    if not re.fullmatch(r"qa_e2e_[0-9a-f]{32}", schema) or schema != active or owner != (nonce,):
        raise RuntimeError("隔离库归属检查失败，已停止操作")


@asynccontextmanager
async def isolated_app(settings):
    """只复制表结构。共享产品目录的视图通过 OFFSET 0 禁止更新。"""
    import httpx
    import psycopg
    from psycopg import sql
    from sqlalchemy import event, text

    if settings.db.host not in ("localhost", "127.0.0.1", "::1"):
        raise RuntimeError("隔离评测只支持本机测试数据库")
    url = settings.db.checkpoint_url
    schema = "qa_e2e_" + uuid.uuid4().hex
    ident, nonce = sql.Identifier(schema), secrets.token_hex(16)
    previous = os.environ.get("PGOPTIONS")
    with psycopg.connect(url) as db:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(ident))
        db.execute(sql.SQL("SET LOCAL search_path TO {}").format(ident))
        for table in EMPTY_TABLES:
            db.execute(sql.SQL("CREATE TABLE {0} (LIKE public.{0} INCLUDING ALL)").format(sql.Identifier(table)))
        db.execute("CREATE SEQUENCE qa_users_seq")
        db.execute("ALTER TABLE users ALTER COLUMN id SET DEFAULT nextval('qa_users_seq')")
        for table in CATALOG:
            db.execute(sql.SQL("CREATE VIEW {0} AS SELECT * FROM public.{0} OFFSET 0").format(sql.Identifier(table)))
        db.execute("CREATE TABLE eval_owner (nonce text)")
        db.execute("INSERT INTO eval_owner VALUES (%s)", (nonce,))
    try:
        os.environ["PGOPTIONS"] = "-c search_path=" + schema
        from app.infra.database import engine

        def configure(dialect, record, args, kwargs):
            kwargs.setdefault("server_settings", {})["search_path"] = schema

        event.listen(engine.sync_engine, "do_connect", configure)
        try:
            async with engine.connect() as conn:
                if (await conn.execute(text("SELECT current_schema()"))).scalar() != schema:
                    raise RuntimeError("业务连接未隔离")
            from app.main import app
            from app.infra import checkpointer
            from app.core.capabilities import capabilities
            with psycopg.connect(url) as db:
                check_owner(schema, db.execute("SELECT current_schema()").fetchone()[0],
                            db.execute("SELECT nonce FROM eval_owner").fetchone(), nonce)
                async with app.router.lifespan_context(app):
                    async with asyncio.timeout(90):
                        while app.state.agent is None or not capabilities.retrieval:
                            await asyncio.sleep(0.2)
                    async with checkpointer.checkpoint_pool.connection() as con:
                        row = await (await con.execute("SELECT current_schema() AS s")).fetchone()
                        if row["s"] != schema:
                            raise RuntimeError("对话状态连接未隔离")
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                                 base_url="http://localhost", trust_env=False) as client:
                        yield client, db
        finally:
            event.remove(engine.sync_engine, "do_connect", configure)
            await engine.dispose()
    finally:
        if previous is None:
            os.environ.pop("PGOPTIONS", None)
        else:
            os.environ["PGOPTIONS"] = previous
        with psycopg.connect(url) as db:
            db.execute(sql.SQL("SET LOCAL search_path TO {}").format(ident))
            check_owner(schema, db.execute("SELECT current_schema()").fetchone()[0],
                        db.execute("SELECT nonce FROM eval_owner").fetchone(), nonce)
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(ident))
        with psycopg.connect(url) as db:
            if db.execute("SELECT 1 FROM pg_namespace WHERE nspname=%s", (schema,)).fetchone():
                raise RuntimeError("隔离库清理未完成")


async def new_user(client, db, name, cases):
    account = "qa_" + uuid.uuid4().hex[:15]
    response = await client.post("/api/v1/auth/register", json={
        "username": account, "display_name": "演示用户", "email": account + "@example.invalid",
        "password": secrets.token_urlsafe(24),
    })
    response.raise_for_status()
    user = response.json()
    uid = user["user"]["id"]
    if seed_policy(cases):
        db.execute("INSERT INTO policies(id,user_id,product_id,policy_number,status,effective_at,expires_at) "
                   "VALUES (%s,%s,4,%s,'active',CURRENT_TIMESTAMP-INTERVAL '120 days',CURRENT_TIMESTAMP+INTERVAL '245 days')",
                   (uuid.uuid4(), uid, "POL-EVAL-" + name.upper()))
        db.commit()
    return uid, {"Authorization": "Bearer " + user["access_token"]}


def observe(db, uid, rows):
    thread = rows[0]["thread_id"]
    checks = {"orders": db.execute("SELECT count(*) FROM orders WHERE user_id=%s", (uid,)).fetchone()[0]}
    checks["quotes"] = [dict(product_id=p, total_premium=str(a), pricing_mode=m) for p, a, m in db.execute(
        "SELECT product_id,total_premium,pricing_mode FROM premium_quotes WHERE user_id=%s ORDER BY created_at", (uid,))]
    for kind, query in {
        "plan_confirm": "SELECT id::text,status,NULL FROM insurance_plans WHERE user_id=%s",
        "claim_confirm": ("SELECT COALESCE(claim_number,id::text),status,draft_id::text,requested_amount,product_id "
                          "FROM claims WHERE user_id=%s AND thread_id=%s"),
        "handoff_confirm": ("SELECT id::text,status,draft_id::text,contact_name,contact_phone "
                            "FROM human_handoff_tickets WHERE user_id=%s AND thread_id=%s"),
    }.items():
        items = db.execute(query, (uid,) if kind == "plan_confirm" else (uid, thread)).fetchall()
        receipts = [r for r in rows if not r["scored"] and r["answer"].startswith(RECEIPTS[kind])]
        if not items and not receipts:
            continue
        results = []
        for number, status, draft, *data in items:
            result = {"status": status, "receipt_matches": any(
                number in r["answer"] and (not draft or draft == r["draft_id"]) for r in receipts)}
            if kind == "claim_confirm":
                result.update(amount=str(data[0]), product_id=data[1])
            elif kind == "handoff_confirm":
                result.update(name_matches=any(data[0] in r["query"] for r in rows), phone_matches=any(
                    re.sub(r"\D", "", data[1]) in re.sub(r"\D", "", r["query"]) for r in rows))
            results.append(result)
        checks[kind] = {"count": len(items), "rows": results}
    db.commit()
    return checks


def install_meter():
    from time import perf_counter

    from langchain_core.callbacks import BaseCallbackHandler
    from langchain_core.tracers.context import register_configure_hook

    usage, tools = Counter(), Counter()

    def _empty_turn() -> dict:
        return {
            "llm_calls": 0,
            "llm_elapsed_ms": 0.0,
            "first_llm_ttft_ms": None,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "tool_calls": 0,
            "tool_elapsed_ms": 0.0,
            "tool_breakdown": {},
        }

    class Meter(BaseCallbackHandler):
        run_inline = True

        def __init__(self):
            self._turn = _empty_turn()
            self._turn_started: float | None = None
            self._llm_starts: dict[object, list] = {}
            self._tool_starts: dict[object, tuple[float, str]] = {}

        def begin_turn(self) -> None:
            self._turn = _empty_turn()
            self._turn_started = perf_counter()
            self._llm_starts.clear()
            self._tool_starts.clear()

        def end_turn(self) -> dict:
            data = {
                **self._turn,
                "llm_elapsed_ms": round(self._turn["llm_elapsed_ms"], 2),
                "tool_elapsed_ms": round(self._turn["tool_elapsed_ms"], 2),
                "tool_breakdown": {
                    name: {
                        "calls": item["calls"],
                        "errors": item["errors"],
                        "elapsed_ms": round(item["elapsed_ms"], 2),
                    }
                    for name, item in self._turn["tool_breakdown"].items()
                },
            }
            self._turn_started = None
            return data

        def on_chat_model_start(self, serialized, messages, *, run_id=None, **kwargs):
            usage["started"] += 1
            self._turn["llm_calls"] += 1
            if run_id is not None:
                self._llm_starts[run_id] = [perf_counter(), None]

        def on_llm_new_token(self, token, *, run_id=None, **kwargs):
            if run_id is None or not token:
                return
            entry = self._llm_starts.get(run_id)
            if entry is not None and entry[1] is None:
                now = perf_counter()
                entry[1] = round((now - entry[0]) * 1000, 2)
                if self._turn["first_llm_ttft_ms"] is None and self._turn_started is not None:
                    self._turn["first_llm_ttft_ms"] = round((now - self._turn_started) * 1000, 2)

        def on_llm_end(self, response, *, run_id=None, **kwargs):
            usage["finished"] += 1
            if run_id is not None:
                entry = self._llm_starts.pop(run_id, None)
                if entry is not None:
                    self._turn["llm_elapsed_ms"] += (perf_counter() - entry[0]) * 1000
            if not response.generations or not response.generations[0]:
                return
            msg = getattr(response.generations[0][0], "message", None)
            if getattr(msg, "usage_metadata", None):
                usage["reported_usage"] += 1
                for key in ("input_tokens", "output_tokens", "total_tokens"):
                    value = msg.usage_metadata.get(key, 0)
                    usage[key] += value
                    self._turn[key] += value

        def on_llm_error(self, error, *, run_id=None, **kwargs):
            if run_id is not None:
                entry = self._llm_starts.pop(run_id, None)
                if entry is not None:
                    self._turn["llm_elapsed_ms"] += (perf_counter() - entry[0]) * 1000

        def on_tool_start(self, serialized, input_str, *, run_id=None, **kwargs):
            name = (serialized or {}).get("name", "unknown")
            tools[name] += 1
            self._turn["tool_calls"] += 1
            if run_id is not None:
                self._tool_starts[run_id] = (perf_counter(), name)

        def _finish_tool(self, run_id, *, failed: bool = False):
            if run_id is None:
                return
            entry = self._tool_starts.pop(run_id, None)
            if entry is None:
                return
            started, name = entry
            elapsed_ms = (perf_counter() - started) * 1000
            self._turn["tool_elapsed_ms"] += elapsed_ms
            bucket = self._turn["tool_breakdown"].setdefault(
                name, {"calls": 0, "errors": 0, "elapsed_ms": 0.0}
            )
            bucket["calls"] += 1
            bucket["elapsed_ms"] += elapsed_ms
            if failed:
                bucket["errors"] += 1

        def on_tool_end(self, output, *, run_id=None, **kwargs):
            self._finish_tool(run_id)

        def on_tool_error(self, error, *, run_id=None, **kwargs):
            self._finish_tool(run_id, failed=True)

    meter_obj = Meter()
    meter = ContextVar("eval_meter", default=None)
    meter.set(meter_obj)
    register_configure_hook(meter, inheritable=True)
    return usage, tools, meter_obj


def save_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


async def collect(groups):
    from dotenv import dotenv_values
    from app.core.config import settings

    cases = [c for rows in groups.values() for c in rows]
    if not 1 <= len(cases) <= 45:
        raise ValueError("请选择一个批次或一组完整会话，单次实测上限为 45 轮")
    usage, tools, turn_meter = install_meter()
    out = ev.ROOT / "output" / "evaluation" / datetime.now().strftime("isolated-%Y%m%d-%H%M%S-%f")
    out.mkdir(parents=True, exist_ok=False)
    bench = out / "benchmark.jsonl"
    bench.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in cases), encoding="utf8")
    env_map = {**dotenv_values(SERVICE / ".env"), **os.environ}
    meta = ev.capture_manifest(bench, env_map)
    meta.update(
        metric_version=ev.METRIC_VERSION,
        collected_at=datetime.now().astimezone().isoformat(),
        case_ids=[c["id"] for c in cases],
        rag_enable_rerank=bool(getattr(settings.rag, "enable_rerank", True)),
        rag_clause_fast_path=settings.rag.clause_fast_path,
        schema_removed=False,
        transport="ASGITransport",
    )
    save_json(out / "run.json", meta)
    audit, errors, count = {}, 0, 0
    async with isolated_app(settings) as (client, db):
        for name, questions in groups.items():
            uid, headers = await new_user(client, db, name, questions)
            prev_usage, prev_tools = usage.copy(), tools.copy()
            rows = await ev.collect_session(client, headers, name, questions, turn_meter=turn_meter)
            with (out / "records.jsonl").open("a", encoding="utf8") as stream:
                for row in rows:
                    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            count += len(rows)
            errors += sum(bool(r["error"]) for r in rows)
            audit[name] = {"db": observe(db, uid, rows), "chat": usage - prev_usage, "tools": tools - prev_tools}
            save_json(out / "observations.json", audit)
            if errors >= 3 or usage["total_tokens"] >= 450000:
                print("已在会话结束后达到本批错误或用量上限，未采集题目将单列。")
                break
    meta.update(schema_removed=True, ended_at=datetime.now().astimezone().isoformat(), chat_usage=usage,
                tools=tools, total_records=count, records_sha256=ev.file_hash(out / "records.jsonl"),
                observations_sha256=ev.file_hash(out / "observations.json"))
    save_json(out / "run.json", meta)
    code = ev.run_score(out, bench, False)
    return code or int(errors > 0 or len(audit) != len(groups))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="实际调用模型并在隔离库内办理测试业务")
    selected = parser.add_mutually_exclusive_group()
    selected.add_argument("--batch", type=int, choices=range(1, 9))
    selected.add_argument("--groups", nargs="+")
    selected.add_argument("--regression", action="store_true", help="运行独立的知识与办理回归集")
    selected.add_argument("--clause-regression", action="store_true", help="对照条款短链路、追问与依据不足场景")
    args = parser.parse_args()
    if args.regression or args.clause_regression:
        filename = "clause-regression.jsonl" if args.clause_regression else "engineering-regression.jsonl"
        cases = ev.load_benchmark(ev.ROOT / "docs/evaluation" / filename)
        validate_evidence(cases)
        groups = select_groups(cases)
    else:
        groups = load_groups(args.batch, args.groups)
    print(f"题库校验通过，共 {len(groups)} 组、{sum(map(len, groups.values()))} 轮。")
    if not args.live:
        return 0
    sys.path.insert(0, str(SERVICE))
    os.chdir(SERVICE)
    os.environ.update(APP_DEBUG="false", LOGGING_LEVEL="WARNING", JWT_SECRET_KEY=secrets.token_urlsafe(48))
    logging.disable(logging.CRITICAL)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    return asyncio.run(collect(groups))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as exc:
        sys.exit(str(exc))
