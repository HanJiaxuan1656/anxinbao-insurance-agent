from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.product.schemas import (
    CandidateCategories,
    CandidateLimit,
    CandidateProduct,
    InsuredAge,
    PremiumThreshold,
    ProductCategory,
    ProductResponse,
)
from app.modules.product.service import ProductService
from app.usecases.factories import (
    build_candidate_recommendation_service,
    build_product_service,
)
from app.usecases.recommendation import CandidateRecommendationService

router = APIRouter(prefix="/api/v1/products", tags=["products"])


async def get_product_service(
    session: AsyncSession = Depends(get_session),
) -> ProductService:
    return build_product_service(session)


async def get_recommendation_service(
    session: AsyncSession = Depends(get_session),
) -> CandidateRecommendationService:
    return build_candidate_recommendation_service(session)


@router.get("", response_model=list[ProductResponse])
async def list_products(
    category: ProductCategory | None = None,
    service: ProductService = Depends(get_product_service),
) -> list[ProductResponse]:
    # 查询并返回产品列表
    return await service.list_products(category)


@router.get("/page", response_model=PageResult[ProductResponse])
async def list_products_paged(
    pagination: Pagination,
    category: ProductCategory | None = None,
    service: ProductService = Depends(get_product_service),
) -> PageResult[ProductResponse]:
    """分页查询在售产品列表。"""
    return await service.list_products_paged(category, pagination)


@router.get("/candidates", response_model=list[CandidateProduct])
async def list_candidates(
    categories: Annotated[CandidateCategories, Query()],
    premium_min: PremiumThreshold | None = None,
    limit_per_category: CandidateLimit = 5,
    insured_age: InsuredAge | None = None,
    gender: Literal["male", "female"] | None = None,
    social_security: Literal["yes", "no"] | None = None,
    service: CandidateRecommendationService = Depends(get_recommendation_service),
) -> list[CandidateProduct]:
    return await service.list_candidates(
        categories=categories,
        premium_min=premium_min,
        limit_per_category=limit_per_category,
        insured_age=insured_age,
        gender=gender,
        social_security=social_security,
    )


@router.get("/{product_id}", response_model=ProductResponse)
async def product_detail(product_id: int, service: ProductService = Depends(get_product_service)):
    if 0 < product_id < 2**63:
        products = await service.list_by_ids([product_id])
        if products and products[0].status == "active":
            return products[0]
    raise HTTPException(404, "产品不存在或已下架")
