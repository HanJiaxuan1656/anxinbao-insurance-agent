from typing import Annotated, Generic, TypeVar

from fastapi import Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from app.core.exceptions import ApplicationError

T = TypeVar("T")


class BaseSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class PageResult(BaseSchema, Generic[T]):
    """统一分页响应：items 为当前页数据，total 为过滤后的总条数。"""

    items: list[T]
    page: int
    page_size: int
    total: int

    @property
    def total_pages(self) -> int:
        if self.page_size <= 0:
            return 0
        return (self.total + self.page_size - 1) // self.page_size


class InvalidPaginationError(ApplicationError):
    status_code = 422
    code = "INVALID_PAGINATION"
    message = "分页参数无效"


class PaginationParams(BaseModel):
    """分页参数：page 从 1 起，page_size 限制 1~100。"""

    model_config = ConfigDict(frozen=True)

    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=20, ge=1, le=100)

    @property
    def offset(self) -> int:
        return (self.page - 1) * self.page_size


def pagination_params(
    page: int = Query(1, ge=1, description="页码，从 1 开始"),
    page_size: int = Query(20, ge=1, le=100, description="每页条数，1~100"),
) -> PaginationParams:
    """FastAPI 依赖：从查询参数解析并校验分页参数。"""
    return PaginationParams(page=page, page_size=page_size)


Pagination = Annotated[PaginationParams, Depends(pagination_params)]
