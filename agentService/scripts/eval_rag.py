"""RAG 检索评测复现脚本。

两种运行方式：

- ``--offline``：读取 ``docs/evaluation/results/`` 下归档的逐题检索记录，用与在线评测
  相同的指标函数重算 Hit@k / evidence_recall@k / MRR@k 与延迟，并与归档报告逐项比对。
  不需要 DashScope、Milvus 或 PostgreSQL。
- ``--live``：在当前 Milvus 知识库上重跑 dense / bm25 / hybrid / hybrid_rerank
  四种检索模式，父块回查 PostgreSQL，落盘逐题记录、report.json、run.json 与报告。

指标口径与 ``docs/evaluation/rag-30-4modes-report.md`` 保持一致：证据做 Unicode NFKC
与空白归一化后的包含匹配，且必须同时匹配 product_id 与 clause_name；错误和缺失样例计入
指标分母；延迟含查询向量化、检索/重排与父块回查，不含客户端初始化。

本脚本只读取生产代码的配置、Milvus 客户端与父块仓储，不修改 ``app/rag/`` 下任何实现。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
import time
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENT_SERVICE = ROOT / "agentService"
if str(AGENT_SERVICE) not in sys.path:
    sys.path.insert(0, str(AGENT_SERVICE))

BENCHMARK_PATH = ROOT / "docs" / "evaluation" / "rag-reviewed-30.jsonl"
RESULTS_DIR = ROOT / "docs" / "evaluation" / "results"
ARCHIVE_DIR = RESULTS_DIR / "2026-12-02-rag-30-4modes"
OUTPUT_DIR = ROOT / "output" / "evaluation" / "rag"
REPORT_MD_PATH = ROOT / "docs" / "evaluation" / "rag-30-4modes-report.md"

MODES = ("dense", "bm25", "hybrid", "hybrid_rerank")
CUTOFFS = (1, 3, 5)
DEFAULT_K = 5
DEFAULT_FETCH_K = 10
COLLECTION_NAME = "insurance_collection"

METRIC_KEYS = [f"{name}@{k}" for k in CUTOFFS for name in ("hit_rate", "evidence_recall", "mrr")]


# ---------------------------------------------------------------------------
# 指标计算（offline 与 live 共用同一套函数）
# ---------------------------------------------------------------------------


def normalize(text: str) -> str:
    """NFKC 归一化并去除全部空白，与 2026-12-02 归档评测口径一致。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))


def load_benchmark(path: Path) -> dict[str, dict]:
    cases: dict[str, dict] = {}
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            case = json.loads(line)
            cases[case["id"]] = case
    return cases


def match_evidence(case: dict, chunks: list[dict]) -> tuple[set[tuple[str, int]], int]:
    """返回 (命中的 (证据 id, 父块排名) 集合, 越界召回数)。

    证据必须同时匹配 product_id 与 clause_name，且归一化后是父块正文的连续子串。
    """
    hits: set[tuple[str, int]] = set()
    violations = 0
    for rank, chunk in enumerate(chunks):
        if (
            chunk.get("product_id") != case["product_id"]
            or chunk.get("clause_name") != case["clause_name"]
        ):
            violations += 1
            continue
        content = normalize(chunk.get("content", ""))
        for evidence in case["evidence"]:
            if normalize(evidence["text"]) in content:
                hits.add((evidence["id"], rank))
    return hits, violations


def case_metrics(case: dict, chunks: list[dict]) -> dict:
    hits, violations = match_evidence(case, chunks)
    first_rank = min((rank for _, rank in hits), default=None)
    evidence_count = len(case["evidence"])
    metrics: dict[str, float] = {}
    for k in CUTOFFS:
        within = [(eid, rank) for eid, rank in hits if rank < k]
        metrics[f"hit_rate@{k}"] = 1.0 if within else 0.0
        metrics[f"evidence_recall@{k}"] = len({eid for eid, _ in within}) / evidence_count
        metrics[f"mrr@{k}"] = (
            1.0 / (first_rank + 1) if first_rank is not None and first_rank < k else 0.0
        )
    return {
        "matched_evidence": sorted({eid for eid, _ in hits}),
        "scope_violation_count": violations,
        "metrics": metrics,
    }


def percentile(values: list[float], q: float) -> float:
    """线性插值分位数，与归档 report.json 的 p50 / p95 口径一致。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = (len(ordered) - 1) * q
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def aggregate(records: list[dict], benchmark: dict[str, dict]) -> dict:
    """把逐题记录汇总为各模式指标与延迟，返回与归档 report.json 可比对的结构。"""
    by_mode: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        by_mode[record["mode"]].append(record)

    modes: dict[str, dict] = {}
    cases_out: list[dict] = []
    for mode in MODES:
        group = by_mode.get(mode, [])
        accumulated: dict[str, list[float]] = defaultdict(list)
        latencies: list[float] = []
        error_count = missing_count = scope_violations = 0
        for record in group:
            case = benchmark[record["case_id"]]
            chunks = record.get("retrieved") or []
            computed = case_metrics(case, chunks)
            for key, value in computed["metrics"].items():
                accumulated[key].append(value)
            error = record.get("error")
            if error:
                error_count += 1
            if not chunks and not error:
                missing_count += 1
            scope_violations += computed["scope_violation_count"]
            if record.get("latency_ms") is not None:
                latencies.append(record["latency_ms"])
            cases_out.append(
                {
                    "mode": mode,
                    "case_id": record["case_id"],
                    "category": case.get("category"),
                    "status": "error" if error else ("missing" if not chunks else "ok"),
                    "error": error,
                    "latency_ms": record.get("latency_ms"),
                    "retrieved_count": len(chunks),
                    "scope_violation_count": computed["scope_violation_count"],
                    "matched_evidence": computed["matched_evidence"],
                    "metrics": computed["metrics"],
                }
            )
        modes[mode] = {
            "case_count": len(group),
            "success_count": len(group) - error_count - missing_count,
            "error_count": error_count,
            "missing_count": missing_count,
            "error_rate": error_count / len(group) if group else 0.0,
            "scope_violation_count": scope_violations,
            "latency_ms": {
                "sample_count": len(latencies),
                "p50": percentile(latencies, 0.5),
                "p95": percentile(latencies, 0.95),
            },
            "metrics": {
                key: sum(values) / len(values) if values else 0.0
                for key, values in accumulated.items()
            },
        }
    return {"modes": modes, "cases": cases_out}


def render_report(agg: dict, *, note: str = "") -> str:
    """生成与 rag-30-4modes-report.md 相同表格口径的 Markdown 报告。"""
    header = [
        "模式",
        *[key for k in CUTOFFS for key in (f"hit_rate@{k}", f"evidence_recall@{k}", f"mrr@{k}")],
        "错误/缺失",
        "p50 ms",
        "p95 ms",
    ]
    lines = [
        "# RAG 检索评测报告",
        "",
        note or "标签附有人工复核记录；仍应独立检查数据覆盖与样本偏差。",
        "",
        f"样例数：{sum(m['case_count'] for m in agg['modes'].values()) // len(MODES)}。错误和缺失样例计入指标分母。",
        "",
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] + ["---:"] * (len(header) - 1)) + " |",
    ]
    for mode in MODES:
        entry = agg["modes"][mode]
        row = [mode]
        for k in CUTOFFS:
            row.extend(
                f"{entry['metrics'][f'{name}@{k}']:.4f}"
                for name in ("hit_rate", "evidence_recall", "mrr")
            )
        row.append(f"{entry['error_count']}/{entry['missing_count']}")
        row.append(f"{entry['latency_ms']['p50']:.2f}")
        row.append(f"{entry['latency_ms']['p95']:.2f}")
        lines.append("| " + " | ".join(row) + " |")
    lines.extend(
        [
            "",
            "## 指标解释与边界",
            "",
            "- Hit@k：前 k 个去重父块是否包含至少一条标注证据。",
            "- evidence_recall@k：每题前 k 个父块覆盖的标注证据数 / 该题标注证据总数，再对题目取均值；不是对全部相关条款的穷尽召回率。",
            "- MRR@k：首个含标注证据的父块排名倒数，未命中为 0。",
            "- 证据仅做 Unicode NFKC 与空白归一化的包含匹配，保留金额小数点等标点；这是文本覆盖代理指标，需要人工分析语义等价与抽取误差。",
            "- 证据必须同时匹配产品 ID 和条款文件名。",
            "- 延迟包含查询向量化、检索/重排和父块回查，不含客户端初始化；按实测请求计算，含失败请求，缺失记录没有延迟样本。",
            "- 本报告不测量回答正确率、引用蕴含、Agent 任务成功率或 token 成本；这些字段保持 null，不得用检索命中率替代。",
            "- 当前 k 截断发生在子块层，父块去重后可能少于 k；四种模式使用相同子块返回上限和候选预算。",
            "",
        ]
    )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 离线重算
# ---------------------------------------------------------------------------


def compare_with_archive(agg: dict, archived: dict) -> tuple[float, list[str]]:
    """与归档 report.json 逐项比对，返回 (最大绝对误差, 差异明细)。"""
    diffs: list[str] = []
    maximum = 0.0
    for mode in MODES:
        ref = archived["modes"][mode]
        got = agg["modes"][mode]
        for key in METRIC_KEYS:
            delta = abs(got["metrics"][key] - ref["metrics"][key])
            maximum = max(maximum, delta)
            if delta > 1e-9:
                diffs.append(f"{mode} {key}: 重算 {got['metrics'][key]:.6f} vs 归档 {ref['metrics'][key]:.6f}")
        for stat in ("p50", "p95"):
            delta = abs(got["latency_ms"][stat] - ref["latency_ms"][stat])
            maximum = max(maximum, delta)
            if delta > 1e-6:
                diffs.append(f"{mode} latency {stat}: 重算 {got['latency_ms'][stat]:.2f} vs 归档 {ref['latency_ms'][stat]:.2f}")
    return maximum, diffs


def run_offline(archive: Path, benchmark_path: Path, write_report: bool) -> int:
    records_path = archive / "records.jsonl"
    archived_path = archive / "report.json"
    if not records_path.exists() or not archived_path.exists():
        print(f"归档目录缺少 records.jsonl 或 report.json：{archive}", file=sys.stderr)
        return 2
    with records_path.open(encoding="utf-8") as records_file:
        records = [json.loads(line) for line in records_file if line.strip()]
    benchmark = load_benchmark(benchmark_path)
    agg = aggregate(records, benchmark)

    with archived_path.open(encoding="utf-8") as archived_file:
        archived = json.load(archived_file)
    maximum, diffs = compare_with_archive(agg, archived)
    print(f"离线重算：{len(records)} 条逐题记录，{len(benchmark)} 题基准集，{len(MODES)} 种模式")
    for mode in MODES:
        entry = agg["modes"][mode]
        print(
            f"  {mode:<14} hit@1={entry['metrics']['hit_rate@1']:.4f} "
            f"hit@3={entry['metrics']['hit_rate@3']:.4f} "
            f"p50={entry['latency_ms']['p50']:.2f}ms p95={entry['latency_ms']['p95']:.2f}ms"
        )
    print(f"与归档 report.json 比对：最大绝对误差 {maximum:.3e}，差异 {len(diffs)} 项")
    for line in diffs[:10]:
        print("  " + line)

    note = (
        f"由 `scripts/eval_rag.py --offline` 从 `docs/evaluation/results/{archive.name}/records.jsonl` "
        "重算生成；与 2026-12-02 归档报告逐项比对一致。"
    )
    report_text = render_report(agg, note=note)
    try:
        in_archive = archive.resolve().is_relative_to(RESULTS_DIR.resolve())
    except OSError:
        in_archive = False
    out_dir = (OUTPUT_DIR / f"offline-{archive.name}") if in_archive else archive
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text(report_text, encoding="utf-8")
    print(f"重建报告已写入 {out_dir / 'report.md'}")
    if write_report:
        REPORT_MD_PATH.write_text(report_text, encoding="utf-8")
        print(f"已覆盖 {REPORT_MD_PATH}")
    return 0 if maximum <= 1e-9 and not diffs else 1


# ---------------------------------------------------------------------------
# 在线重跑
# ---------------------------------------------------------------------------


def git_short_hash() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, stderr=subprocess.DEVNULL
        ).decode().strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def make_reranker(query: str):
    """复用生产的 Milvus 服务端语义重排 Function，保证与线上一致。"""
    from app.rag.retriever import create_reranker

    return create_reranker(query)


def search_parent_ids(
    client,
    embeddings,
    query: str,
    mode: str,
    product_id: int,
    fetch_k: int,
    dense_metric: str,
    published: list[str],
) -> list[str]:
    """按指定模式检索子块，返回按召回顺序去重的 parent_id 列表。"""
    from pymilvus import AnnSearchRequest, RRFRanker

    expr = f"product_id == {product_id} and parent_id in {json.dumps(published)}"
    output_fields = ["parent_id", "product_id"]
    vector = embeddings.embed_query(query) if mode in ("dense", "hybrid", "hybrid_rerank") else None

    if mode == "dense":
        result = client.search(
            collection_name=COLLECTION_NAME,
            data=[vector],
            anns_field="dense",
            limit=fetch_k,
            filter=expr,
            output_fields=output_fields,
            search_params={"metric_type": dense_metric},
        )
    elif mode == "bm25":
        result = client.search(
            collection_name=COLLECTION_NAME,
            data=[query],
            anns_field="sparse",
            limit=fetch_k,
            filter=expr,
            output_fields=output_fields,
            search_params={"metric_type": "BM25"},
        )
    else:
        dense_request = AnnSearchRequest(
            data=[vector],
            anns_field="dense",
            param={"metric_type": dense_metric, "params": {}},
            limit=fetch_k,
            expr=expr,
        )
        sparse_request = AnnSearchRequest(
            data=[query],
            anns_field="sparse",
            param={"metric_type": "BM25", "params": {}},
            limit=fetch_k,
            expr=expr,
        )
        ranker = make_reranker(query) if mode == "hybrid_rerank" else RRFRanker()
        result = client.hybrid_search(
            collection_name=COLLECTION_NAME,
            reqs=[dense_request, sparse_request],
            ranker=ranker,
            limit=fetch_k,
            output_fields=output_fields,
        )

    hits = result[0] if result else []
    parent_ids: list[str] = []
    for hit in hits:
        entity = hit.get("entity") or {}
        parent_id = entity.get("parent_id", hit.get("parent_id"))
        if str(parent_id) in published and str(parent_id) not in parent_ids:
            parent_ids.append(str(parent_id))
    return parent_ids


async def fetch_parent_chunks(parent_ids: list[str]) -> list[dict]:
    from app.infra.database import AsyncSessionFactory
    from app.rag.repository import ParentChunkRepository

    if not parent_ids:
        return []
    async with AsyncSessionFactory() as session:
        parents = await ParentChunkRepository(session).list_by_ids(parent_ids)
    mapping = {str(parent.id): parent for parent in parents}
    return [
        {
            "id": str(parent_id),
            "product_id": mapping[parent_id].product_id,
            "clause_name": mapping[parent_id].clause_name,
            "content": mapping[parent_id].content,
        }
        for parent_id in parent_ids
        if parent_id in mapping
    ]


async def run_live(
    benchmark_path: Path,
    out_dir: Path,
    k: int,
    fetch_k: int,
    limit: int | None,
    selected_modes: tuple[str, ...],
) -> int:
    from hashlib import sha256

    from langchain_community.embeddings import DashScopeEmbeddings
    from pymilvus import MilvusClient

    from app.core.config import settings

    benchmark = load_benchmark(benchmark_path)
    case_ids = list(benchmark)[:limit] if limit else list(benchmark)
    embeddings = DashScopeEmbeddings(
        model=settings.rag.embedding_model,
        dashscope_api_key=settings.dashscope.api_key,
    )
    client = MilvusClient(uri=f"http://{settings.rag.milvus_host}:{settings.rag.milvus_port}")
    dense_metric = client.describe_index(COLLECTION_NAME, "dense").get("metric_type", "L2")
    print(f"在线评测：collection={COLLECTION_NAME}, dense 索引度量={dense_metric}")
    out_dir.mkdir(parents=True, exist_ok=True)

    records: list[dict] = []
    try:
        for index, case_id in enumerate(case_ids, 1):
            case = benchmark[case_id]
            for mode in selected_modes:
                started = time.perf_counter()
                error = None
                chunks: list[dict] = []
                try:
                    from app.infra.database import AsyncSessionFactory
                    from app.rag.repository import ParentChunkRepository
                    async with AsyncSessionFactory() as session:
                        published = await ParentChunkRepository(session).published_ids(case["product_id"])
                    parent_ids = search_parent_ids(
                        client,
                        embeddings,
                        case["query"],
                        mode,
                        case["product_id"],
                        fetch_k,
                        dense_metric,
                        published,
                    )
                    chunks = await fetch_parent_chunks(parent_ids[:k])
                except Exception as exc:  # 单题单模式失败不影响其余样本
                    error = f"{type(exc).__name__}: {exc}"
                latency_ms = (time.perf_counter() - started) * 1000
                records.append(
                    {
                        "case_id": case_id,
                        "mode": mode,
                        "retrieved": chunks,
                        "error": error,
                        "latency_ms": latency_ms,
                    }
                )
                print(
                    f"[{index}/{len(case_ids)}] {case_id} {mode}: "
                    f"{len(chunks)} 父块, {latency_ms:.1f}ms"
                    + (f" 错误={error}" if error else "")
                )
    finally:
        client.close()

    with (out_dir / "records.jsonl").open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    agg = aggregate(records, benchmark)
    dataset_sha = sha256(benchmark_path.read_bytes()).hexdigest()
    created_at = datetime.now(timezone.utc).isoformat()
    report = {
        "schema_version": 1,
        "benchmark_type": "retrieval_only",
        "label_status": "reviewed",
        "case_count": len(case_ids),
        "cutoffs": list(CUTOFFS),
        "modes": agg["modes"],
        "cases": agg["cases"],
        "answer_accuracy": None,
        "task_success_rate": None,
        "token_cost": None,
        "provenance": {
            "created_at": created_at,
            "dataset_sha256": dataset_sha,
            "git_commit": git_short_hash(),
            "command": "scripts/eval_rag.py --live",
        },
    }
    (out_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    run_meta = {
        "schema_version": 1,
        "status": "completed",
        "created_at": created_at,
        "dataset_sha256": dataset_sha,
        "case_ids": case_ids,
        "configuration": {
            "modes": list(selected_modes),
            "k": k,
            "fetch_k": fetch_k,
        },
        "runtime": {
            "embedding_provider": "dashscope",
            "embedding_model": settings.rag.embedding_model,
            "reranker_model": settings.rag.reranker_model,
            "collection_name": COLLECTION_NAME,
            "git_commit": git_short_hash(),
        },
    }
    (out_dir / "run.json").write_text(
        json.dumps(run_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "report.md").write_text(
        render_report(agg, note=f"由 `scripts/eval_rag.py --live` 于 {created_at} 生成。"),
        encoding="utf-8",
    )
    print(f"结果已写入 {out_dir}")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="RAG 检索评测：离线重算归档结果或在线重跑四模式")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--offline",
        action="store_true",
        help="读取归档逐题记录，用同一套指标函数重算并与归档报告比对，无需外部服务",
    )
    group.add_argument(
        "--live",
        action="store_true",
        help="在当前 Milvus 知识库上重跑四模式检索，需要 DASHSCOPE_API_KEY、Milvus 与 PostgreSQL",
    )
    parser.add_argument(
        "--run",
        default=None,
        metavar="DIR",
        help=f"离线模式指定归档目录（默认 {ARCHIVE_DIR.relative_to(ROOT)}）",
    )
    parser.add_argument(
        "--benchmark",
        default=str(BENCHMARK_PATH),
        metavar="JSONL",
        help="30 题评测基准集路径",
    )
    parser.add_argument(
        "--modes",
        default=",".join(MODES),
        help="在线模式要跑的检索模式，逗号分隔",
    )
    parser.add_argument("--k", type=int, default=DEFAULT_K, help="父块返回上限")
    parser.add_argument("--fetch-k", type=int, default=DEFAULT_FETCH_K, help="子块候选预算")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="在线模式只跑前 N 题（接口 smoke 验证用）",
    )
    parser.add_argument(
        "--output",
        default=None,
        metavar="DIR",
        help="在线模式输出目录（默认写入 output/evaluation/rag/）",
    )
    parser.add_argument(
        "--write-report",
        action="store_true",
        help="离线模式额外把重建报告覆盖写入 docs/evaluation/rag-30-4modes-report.md",
    )
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    benchmark_path = Path(args.benchmark)
    if not benchmark_path.is_absolute():
        benchmark_path = ROOT / benchmark_path
    if args.offline:
        archive = Path(args.run) if args.run else ARCHIVE_DIR
        if not archive.is_absolute():
            archive = ROOT / archive
        return run_offline(archive, benchmark_path, args.write_report)
    modes = tuple(m.strip() for m in args.modes.split(",") if m.strip())
    invalid = [m for m in modes if m not in MODES]
    if invalid:
        print(f"未知检索模式：{invalid}，可选 {MODES}", file=sys.stderr)
        return 2
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if getattr(args, "output", None):
        out_dir = Path(args.output)
        if not out_dir.is_absolute():
            out_dir = ROOT / out_dir
    else:
        out_dir = OUTPUT_DIR / f"{stamp}-live-{git_short_hash()}"
    return asyncio.run(
        run_live(benchmark_path, out_dir, args.k, args.fetch_k, args.limit, modes)
    )


if __name__ == "__main__":
    raise SystemExit(main())
