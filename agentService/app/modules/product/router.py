from fastapi import APIRouter, Depends , Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.product.schemas import (
    CandidateCategories,
    CandidateLimit,
    InsuredAge,
    PremiumThreshold,
    ProductCategory,
    ProductResponse,
)
from app.modules.product.service import ProductService
from typing import Annotated

router = APIRouter(prefix="/api/v1/products", tags=["products"])

async def get_product_service(
    session: AsyncSession = Depends(get_session),
) -> ProductService:
    return ProductService(session)

@router.get("", response_model=list[ProductResponse])
async def list_products(
    category: ProductCategory | None = None,
    service: ProductService = Depends(get_product_service),
) -> list[ProductResponse]:
    # 查询并返回产品列表
    return await service.list_products(category)  #自动转类型

@router.get("/page", response_model=PageResult[ProductResponse])
async def list_products_paged(
    pagination: Pagination,
    category: ProductCategory | None = None,
    service: ProductService = Depends(get_product_service),
) -> PageResult[ProductResponse]:
    """分页查询在售产品列表。"""
    return await service.list_products_paged(category, pagination)


@router.get("/candidates", response_model=list[ProductResponse])
async def list_candidates(
    categories: Annotated[CandidateCategories, Query()],
    premium_min: PremiumThreshold | None = None,
    limit_per_category: CandidateLimit = 5,
    insured_age: InsuredAge | None = None,
    service: ProductService = Depends(get_product_service),
) -> list[ProductResponse]:
    return await service.list_candidates(
        categories=categories,
        premium_min=premium_min,
        limit_per_category=limit_per_category,
        insured_age=insured_age,
    )
