from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

from app.modules.product.schemas import PremiumThreshold, ProductCategory


class InsurancePlanItemCreate(BaseModel):
    """保险方案项"""

    product_id: int = Field(gt=0)
    product_name: str = Field(description="产品的名称") # 用于方案展示
    category: ProductCategory = Field(description="产品的险种类型") # 用于方案展示
    priority: int = Field(default=1, ge=1)
    recommendation_reason: str | None = None
    annual_premium_budget: PremiumThreshold | None = Field(
        default=None, description="该产品的年缴预算参考，最多两位小数"
    )
    model_config = {"from_attributes": True}


class InsurancePlanCreate(BaseModel):
    """保险方案"""

    plan_name: str = Field(min_length=1, max_length=120)
    summary: str | None = None
    insured_profile: dict[str, Any] = Field(default_factory=dict)
    items: list[InsurancePlanItemCreate] = Field(min_length=1)
    status: Literal["uninsured"] = Field(default="uninsured", description="新方案的投保状态")
    model_config = {"from_attributes": True}

    @model_validator(mode="after")
    def validate_items(self):
        product_ids = [item.product_id for item in self.items]
        if len(product_ids) != len(set(product_ids)):
            raise ValueError("同一方案不能重复包含相同的 product_id，请合并重复产品后重试")
        total = sum(
            (item.annual_premium_budget for item in self.items if item.annual_premium_budget is not None),
            Decimal("0"),
        )
        if total > Decimal("999999999999.99"):
            raise ValueError("方案年缴总预算超出允许范围")
        return self


class InsurancePlanDelete(BaseModel):
    """删除当前用户明确指定的保险方案。"""

    model_config = ConfigDict(extra="forbid")

    plan_id: UUID | None = Field(
        default=None, description="指定保险方案的真实ID，先用 find_insurance_plan 查询；不能与 all_plans=true 同用"
    )
    all_plans: bool = Field(
        default=False, description="仅在用户明确要求处理其全部已保存方案时设为true；省略不会默认批量删除"
    )

    @model_validator(mode="after")
    def validate_scope(self):
        if self.plan_id is not None and self.all_plans:
            raise ValueError("不能同时指定 plan_id 和 all_plans=true，请明确删除范围")
        if self.plan_id is None and not self.all_plans:
            raise ValueError("必须指定 plan_id，或显式设置 all_plans=true，不能省略删除范围")
        return self


class InsurancePlanDeleteResult(BaseModel):
    """只报告实际修改的方案，重复删除返回零条，同时报告受保护未删除的方案。"""

    affected_plan_ids: list[UUID] = Field(default_factory=list)
    protected_plan_ids: list[UUID] = Field(default_factory=list)

    @computed_field
    @property
    def affected_count(self) -> int:
        return len(self.affected_plan_ids)

    @computed_field
    @property
    def protected_count(self) -> int:
        return len(self.protected_plan_ids)


class PersonalProfileRead(BaseModel):
    """某个已保存方案中的画像快照，保留其来源而不合并多个画像。"""

    plan_id: UUID
    plan_name: str
    insured_profile: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class PersonalProfileQueryResult(BaseModel):
    """当前用户的非空画像快照查询结果。"""

    profiles: list[PersonalProfileRead] = Field(default_factory=list)

    @computed_field
    @property
    def has_profile(self) -> bool:
        return bool(self.profiles)


class InsurancePlanItemRead(BaseModel):
    """保险方案项（读取模型）"""

    id: UUID
    product_id: int
    product_name: str
    category: str
    image_url: str | None = None
    priority: int
    recommendation_reason: str | None
    annual_premium_budget: Decimal | None
    status: str
    pending_order_id: UUID | None = None
    model_config = {"from_attributes": True}


class InsurancePlanRead(BaseModel):
    """保险方案（读取模型）"""

    id: UUID
    plan_name: str
    summary: str | None
    insured_profile: dict[str, Any]
    annual_premium_budget: Decimal | None
    status: str
    created_at: datetime
    updated_at: datetime
    items: list[InsurancePlanItemRead]
    model_config = {"from_attributes": True}


class PlanTarget(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    plan_name: str
    updated_at: datetime


class PlanChange(BaseModel):
    """目标列表由后端生成，确认请求只接受草稿编号和决策。"""

    operation: Literal["update", "delete"]
    targets: list[PlanTarget] = Field(min_length=1)
    protected_count: int = 0
    original: InsurancePlanRead | None = None
    replacement: InsurancePlanCreate | None = None

    @model_validator(mode="after")
    def check_operation(self):
        if self.operation == "update":
            if (len(self.targets) != 1 or self.replacement is None or self.original is None
                    or self.original.id != self.targets[0].id):
                raise ValueError("修改方案需要唯一原方案和完整新草稿")
        elif self.replacement is not None:
            raise ValueError("删除方案不能同时提交新草稿")
        return self
