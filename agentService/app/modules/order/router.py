from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id

from app.usecases.factories import build_order_checkout_usecase
from app.usecases.order_checkout import OrderCheckoutUseCase

from .schemas import OrderCreate, OrderPaymentResult, OrderRead

router = APIRouter(prefix="/api/v1/orders", tags=["订单接口"])


def get_order_service(
    session: AsyncSession = Depends(get_session),
) -> OrderCheckoutUseCase:
    return build_order_checkout_usecase(session)


@router.post("", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
async def create_order(
    payload: OrderCreate,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: OrderCheckoutUseCase = Depends(get_order_service),
) -> OrderRead:
    """校验投保单与核保规则，生成待支付订单。"""
    return await service.create_order(user_id, payload)


@router.get("", response_model=list[OrderRead])
async def list_orders(
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: OrderCheckoutUseCase = Depends(get_order_service),
) -> list[OrderRead]:
    """查询当前用户的全部订单。"""
    return await service.list_orders(user_id)


@router.get("/page", response_model=PageResult[OrderRead])
async def list_orders_paged(
    user_id: Annotated[int, Depends(get_current_user_id)],
    pagination: Pagination,
    service: OrderCheckoutUseCase = Depends(get_order_service),
) -> PageResult[OrderRead]:
    """分页查询当前用户的订单。"""
    return await service.list_orders_paged(user_id, pagination)


@router.get("/{order_id}", response_model=OrderRead)
async def get_order(
    order_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: OrderCheckoutUseCase = Depends(get_order_service),
) -> OrderRead:
    """查询当前用户指定的订单详情。"""
    return await service.get_order(user_id, order_id)


@router.post("/{order_id}/pay", response_model=OrderPaymentResult)
async def pay_order(
    order_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: OrderCheckoutUseCase = Depends(get_order_service),
) -> OrderPaymentResult:
    """模拟支付确认并幂等签发保单。"""
    return await service.pay_order(user_id, order_id)


@router.post("/{order_id}/cancel", response_model=OrderRead)
async def cancel_order(
    order_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: OrderCheckoutUseCase = Depends(get_order_service),
) -> OrderRead:
    """取消本人名下待支付订单。"""
    return await service.cancel_order(user_id, order_id)
