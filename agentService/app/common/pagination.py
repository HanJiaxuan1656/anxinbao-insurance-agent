"""数据库分页查询工具：对 SQLAlchemy Select 统一执行 count + limit/offset。"""

from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PaginationParams

LEGACY_LIST_LIMIT = 200


async def paginate_scalars(
    session: AsyncSession,
    statement: Select[Any],
    pagination: PaginationParams,
) -> tuple[list[Any], int]:
    """对返回单列 ORM 实体的查询分页，返回（当前页实体列表, 总条数）。"""
    total = int(
        await session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        or 0
    )
    rows = await session.scalars(
        statement.limit(pagination.page_size).offset(pagination.offset)
    )
    return list(rows.all()), total


async def paginate_rows(
    session: AsyncSession,
    statement: Select[Any],
    pagination: PaginationParams,
) -> tuple[list[Any], int]:
    """对返回多列（join）的查询分页，返回（当前页 Row 列表, 总条数）。"""
    total = int(
        await session.scalar(
            select(func.count()).select_from(statement.order_by(None).subquery())
        )
        or 0
    )
    result = await session.execute(
        statement.limit(pagination.page_size).offset(pagination.offset)
    )
    return list(result.all()), total
