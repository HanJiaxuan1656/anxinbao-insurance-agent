from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.core.exceptions import ApplicationError
from app.modules.insurance_plan.service import InsurancePlanService

from .repository import OrderRepository
from .schemas import OrderRead


class OrderNotFoundError(ApplicationError):
    status_code = 404
    code = "ORDER_NOT_FOUND"
    message = "订单不存在或不属于当前用户"


class OrderService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = OrderRepository(session)
        self.plan_service = InsurancePlanService(session)

    async def list_orders(self, user_id: int) -> list[OrderRead]:
        await self.plan_service.backfill_insured_assets(user_id)
        orders = await self.repository.list_by_user(user_id)
        return [OrderRead.model_validate(order) for order in orders]

    async def list_orders_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[OrderRead]:
        await self.plan_service.backfill_insured_assets(user_id)
        orders, total = await self.repository.list_by_user_paged(user_id, pagination)
        return PageResult(
            items=[OrderRead.model_validate(order) for order in orders],
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def get_order(self, user_id: int, order_id: UUID) -> OrderRead:
        order = await self.repository.find_owned(user_id, order_id)
        if order is None:
            raise OrderNotFoundError
        return OrderRead.model_validate(order)
