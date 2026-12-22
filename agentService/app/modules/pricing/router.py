from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id
from app.modules.pricing.schemas import (
    PremiumQuoteRead,
    PricingSchemaRead,
    QuoteCreate,
)
from app.modules.pricing.service import PricingService
from app.usecases.factories import build_pricing_service

router = APIRouter(prefix="/api/v1", tags=["保费试算接口"])


def get_pricing_service(
    session: AsyncSession = Depends(get_session),
) -> PricingService:
    return build_pricing_service(session)


@router.get(
    "/products/{product_id}/pricing-schema",
    response_model=PricingSchemaRead,
)
async def get_product_pricing_schema(
    product_id: int,
    scenario: str = Query(default="premium_by_coverage", min_length=1, max_length=80),
    service: PricingService = Depends(get_pricing_service),
) -> PricingSchemaRead:
    """获取指定产品的动态保费试算表单定义（公开）。"""
    return await service.get_pricing_schema(product_id, scenario=scenario)


@router.post(
    "/quotes",
    response_model=PremiumQuoteRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_quote(
    payload: QuoteCreate,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: PricingService = Depends(get_pricing_service),
) -> PremiumQuoteRead:
    """根据产品与试算参数实时计算保费并生成试算单。"""
    return await service.create_quote(user_id=user_id, data=payload)


@router.get(
    "/quotes/{quote_id}",
    response_model=PremiumQuoteRead,
)
async def get_quote(
    quote_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: PricingService = Depends(get_pricing_service),
) -> PremiumQuoteRead:
    """查询当前用户名下指定的保费试算单。"""
    return await service.get_quote(user_id=user_id, quote_id=quote_id)
