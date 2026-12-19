import argparse
import asyncio
import re
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

from app.core.config import settings
from app.core.logging import configure_logging, get_logger
from app.infra.database import AsyncSessionFactory, close_database
from app.modules.product.models import Product
from app.modules.product.repository import ProductRepository
from app.rag.pipeline import RAGPipeline


logger = get_logger(__name__)


def parse_product_ids(raw: str | None) -> list[int] | None:
    """解析命令行产品 ID，支持逗号列表与闭区间，如 13-24 或 13,15,20。

    返回 None 表示不筛选（导入全部 active 产品）。
    """
    if raw is None or not raw.strip():
        return None
    ids: set[int] = set()
    for token in raw.split(","):
        token = re.sub(r"\s+", "", token)
        if not token:
            continue
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", token)
        if match is None:
            raise ValueError(f"无效的产品 ID 片段：{token!r}")
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) is not None else start
        if start < 1 or end < start or end - start > 1000:
            raise ValueError(f"无效的产品 ID 区间：{token!r}")
        ids.update(range(start, end + 1))
    if not ids:
        raise ValueError("未解析到任何产品 ID")
    return sorted(ids)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="将 active 保险产品的条款导入 RAG 知识库"
    )
    parser.add_argument(
        "--product-ids",
        default=None,
        metavar="IDS",
        help=(
            "仅导入指定产品 ID，支持逗号列表与闭区间，"
            "如 13-24 或 13,15,20；不传则导入全部 active 产品"
        ),
    )
    parser.add_argument(
        "--prefer-optimized",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "优先复用 data/optimized/ 下已生成的 Markdown（仅对非 .md 条款生效），"
            "命中时跳过 MinerU 解析与整篇模型优化；传 --no-prefer-optimized 可强制重新解析优化；"
            "未传时跟随环境变量 RAG_PREFER_OPTIMIZED（默认 false）"
        ),
    )
    parser.add_argument(
        "--if-empty",
        action="store_true",
        help="解析前逐产品检查原条款、处理配置、父块和向量；跳过完整产品并修复缺失或中断的导入",
    )
    parser.add_argument(
        "--prune-orphan-parents",
        action="store_true",
        help="导入完成后清理超过宽限期且已从清单淘汰的历史孤儿父块",
    )
    parser.add_argument(
        "--orphan-grace-hours",
        type=int,
        default=24,
        help="孤儿父块清理宽限时间（小时，默认 24），避免影响在途检索",
    )
    parser.add_argument("--preview-prune", action="store_true", help="只预览清理数量，不执行导入或删除")
    parser.add_argument("--restore-previous", type=int, metavar="PRODUCT_ID", help="校验并回切单个产品的上一版清单")
    return parser


async def find_all_products(product_ids: list[int] | None = None) -> list[Product]:
    async with AsyncSessionFactory() as session:
        repository = ProductRepository(session)
        products = await repository.find_by_category()
    if product_ids is None:
        return products
    available = {product.id for product in products}
    missing = [pid for pid in product_ids if pid not in available]
    if missing:
        raise ValueError(
            f"指定的产品 ID 不存在或非 active 状态：{missing}"
        )
    selected = set(product_ids)
    return [product for product in products if product.id in selected]


async def main(
    product_ids: list[int] | None = None,
    *,
    prefer_optimized: bool | None = None,
    if_empty: bool = False,
    prune_orphan_parents: bool = False,
    orphan_grace_hours: int = 24,
    preview_prune: bool = False,
    restore_previous: int | None = None,
) -> None:
    configure_logging(settings.logging.level)
    if not preview_prune and not restore_previous and not settings.dashscope.api_key.strip():
        raise ValueError("导入条款需配置 DASHSCOPE_API_KEY")

    async with AsyncExitStack() as resources:
        # 逐一注册清理：初始化或任何关闭步骤失败时，其余资源仍会释放。
        resources.push_async_callback(close_database)
        pipeline = await resources.enter_async_context(
            RAGPipeline(prefer_optimized=prefer_optimized)
        )

        if restore_previous is not None:
            if product_ids or preview_prune or prune_orphan_parents or if_empty:
                raise ValueError("回切必须独立执行")
            await pipeline.restore_previous(restore_previous)
            return
        if orphan_grace_hours < 1:
            raise ValueError("宽限时间必须至少一小时")
        if preview_prune:
            await pipeline.prune_orphan_parents(older_than_hours=orphan_grace_hours,
                                               product_ids=product_ids, preview=True)
            return
        products = await find_all_products(product_ids)
        logger.info(
            "开始构建RAG知识库",
            product_count=len(products),
            product_ids=product_ids,
            prefer_optimized=pipeline.prefer_optimized,
        )

        for index, product in enumerate(products, start=1):
            logger.info(
                "开始处理保险产品",
                progress=f"{index}/{len(products)}",
                product_id=product.id,
                product_name=product.name,
            )
            await pipeline.ingest(product, resume=if_empty)

        if prune_orphan_parents:
            await pipeline.prune_orphan_parents(
                older_than_hours=orphan_grace_hours,
                product_ids=product_ids,
            )

        logger.info("RAG知识库构建完成", product_count=len(products))


if __name__ == "__main__":
    args = build_arg_parser().parse_args()
    try:
        selected_ids = parse_product_ids(args.product_ids)
    except ValueError as exc:
        raise SystemExit(f"参数错误：{exc}") from exc
    asyncio.run(
        main(
            selected_ids,
            prefer_optimized=args.prefer_optimized,
            if_empty=args.if_empty,
            prune_orphan_parents=args.prune_orphan_parents,
            restore_previous=args.restore_previous,
            preview_prune=args.preview_prune,
            orphan_grace_hours=args.orphan_grace_hours,
        )
    )
