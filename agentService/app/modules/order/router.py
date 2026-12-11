from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id

from .schemas import OrderRead
from .service import OrderService

router = APIRouter(prefix="/api/v1/orders", tags=["订单接口"])


def get_order_service(
    session: AsyncSession = Depends(get_session),
) -> OrderService:
    return OrderService(session)


@router.get("", response_model=list[OrderRead])
async def list_orders(
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: OrderService = Depends(get_order_service),
) -> list[OrderRead]:
    """查询当前用户的全部订单。"""
    return await service.list_orders(user_id)


@router.get("/page", response_model=PageResult[OrderRead])
async def list_orders_paged(
    user_id: Annotated[int, Depends(get_current_user_id)],
    pagination: Pagination,
    service: OrderService = Depends(get_order_service),
) -> PageResult[OrderRead]:
    """分页查询当前用户的订单。"""
    return await service.list_orders_paged(user_id, pagination)


@router.get("/{order_id}", response_model=OrderRead)
async def get_order(
    order_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: OrderService = Depends(get_order_service),
) -> OrderRead:
    """查询当前用户指定的订单详情。"""
    return await service.get_order(user_id, order_id)
