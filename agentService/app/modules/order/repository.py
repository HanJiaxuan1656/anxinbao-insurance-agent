from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import paginate_scalars
from app.common.schemas import PaginationParams
from app.modules.insurance_plan.models import InsurancePlan, InsurancePlanItem
from app.modules.policy.models import Policy
from app.modules.product.models import Product

from .models import Order


class OrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_user(self, user_id: int) -> list[Order]:
        result = await self.session.scalars(
            select(Order)
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc(), Order.id.desc())
        )
        return list(result.all())

    async def list_by_user_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[Order], int]:
        statement = (
            select(Order)
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc(), Order.id.desc())
        )
        return await paginate_scalars(self.session, statement, pagination)

    async def find_owned(
        self, user_id: int, order_id: UUID, *, for_update: bool = False
    ) -> Order | None:
        statement = select(Order).where(Order.id == order_id, Order.user_id == user_id)
        if for_update:
            statement = statement.with_for_update()
        return await self.session.scalar(statement)

    async def find_by_idempotency_key(self, idempotency_key: str) -> Order | None:
        return await self.session.scalar(
            select(Order).where(Order.idempotency_key == idempotency_key)
        )

    async def find_owned_plan_item(
        self,
        user_id: int,
        plan_id: UUID,
        item_id: UUID,
        *,
        for_update: bool = False,
    ) -> tuple[InsurancePlan, InsurancePlanItem, list[InsurancePlanItem]] | None:
        plan_stmt = select(InsurancePlan).where(
            InsurancePlan.id == plan_id,
            InsurancePlan.user_id == user_id,
        )
        if for_update:
            plan_stmt = plan_stmt.with_for_update()
        plan_orm = await self.session.scalar(plan_stmt)
        if plan_orm is None:
            return None

        items_stmt = (
            select(InsurancePlanItem)
            .where(InsurancePlanItem.plan_id == plan_id)
            .order_by(InsurancePlanItem.priority)
        )
        if for_update:
            items_stmt = items_stmt.with_for_update()
        items = list((await self.session.scalars(items_stmt)).all())
        target_item = next((item for item in items if item.id == item_id), None)
        if target_item is None:
            return None
        return plan_orm, target_item, items

    async def find_policy_by_application_no(
        self, application_no: str
    ) -> tuple[Policy, Product] | None:
        row = (
            await self.session.execute(
                select(Policy, Product)
                .join(Product, Product.id == Policy.product_id)
                .where(Policy.application_no == application_no)
            )
        ).first()
        if row is None:
            return None
        return row[0], row[1]

    async def find_active_product(self, product_id: int) -> Product | None:
        return await self.session.scalar(
            select(Product).where(Product.id == product_id, Product.status == "active")
        )

    async def create_order(self, order: Order) -> Order:
        self.session.add(order)
        await self.session.flush()
        return order

    async def create_policy(self, policy: Policy) -> Policy:
        self.session.add(policy)
        await self.session.flush()
        return policy
