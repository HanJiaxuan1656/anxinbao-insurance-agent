import argparse
import asyncio
import re
import sys
from contextlib import AsyncExitStack
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import select

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / ".env")

from app.core.config import settings
from app.core.logging import configure_logging, get_logger
from app.infra.database import AsyncSessionFactory, close_database
from app.modules.product.models import Product
from app.modules.product.repository import ProductRepository
from app.rag.models import ParentChunk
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
        help="仅当知识库 parent_chunks 表尚无记录时执行导入；已有数据时直接跳过并成功退出",
    )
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


async def has_existing_knowledge() -> bool:
    """检查知识库父块表中是否已存在导入记录。"""
    async with AsyncSessionFactory() as session:
        result = await session.execute(select(ParentChunk.id).limit(1))
        return result.scalar_one_or_none() is not None


async def main(
    product_ids: list[int] | None = None,
    *,
    prefer_optimized: bool | None = None,
    if_empty: bool = False,
) -> None:
    configure_logging(settings.logging.level)

    async with AsyncExitStack() as resources:
        # 逐一注册清理：初始化或任何关闭步骤失败时，其余资源仍会释放。
        resources.push_async_callback(close_database)
        if if_empty and await has_existing_knowledge():
            logger.info("知识库已有父块记录，按 --if-empty 跳过本次导入")
            return

        pipeline = await resources.enter_async_context(
            RAGPipeline(prefer_optimized=prefer_optimized)
        )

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
            await pipeline.ingest(product)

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
        )
    )
