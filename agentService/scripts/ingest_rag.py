import asyncio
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


async def find_all_products() -> list[Product]:
    async with AsyncSessionFactory() as session:
        repository = ProductRepository(session)
        return await repository.find_by_category()


async def main() -> None:
    configure_logging(settings.logging.level)

    async with AsyncExitStack() as resources:
        # 逐一注册清理：初始化或任何关闭步骤失败时，其余资源仍会释放。
        resources.push_async_callback(close_database)
        pipeline = await resources.enter_async_context(RAGPipeline())

        products = await find_all_products()
        logger.info("开始构建RAG知识库", product_count=len(products))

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
    asyncio.run(main())
