from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.common.schemas import BaseSchema


ProductCategory = Literal["medical", "critical_illness", "life", "accident"]
CandidateCategories = Annotated[list[ProductCategory], Field(min_length=1)]
CandidateLimit = Annotated[int, Field(ge=1, le=100)]
InsuredAge = Annotated[int, Field(ge=0, le=105)]
PremiumThreshold = Annotated[
    Decimal, Field(ge=0, max_digits=14, decimal_places=2)
]


class CandidateProductQuery(BaseModel):
    """HTTP、工具和服务共用的候选产品查询约束。"""

    categories: CandidateCategories
    premium_min: PremiumThreshold | None = None
    limit_per_category: CandidateLimit = 5
    insured_age: InsuredAge | None = None


class ProductResponse(BaseSchema):
    """保险产品响应结果"""

    id: int
    name: str
    clause_name: str
    category: str
    insurer: str
    image_url: str | None
    description: str | None
    min_premium: Decimal | None
    max_premium: Decimal | None
    target_group: str | None
    highlights: list[str] | None
    status: str


class CandidateProduct(ProductResponse):
    estimated_premium: Decimal | None = None
    pricing_mode: str | None = None
    estimate_answers: dict | None = None
