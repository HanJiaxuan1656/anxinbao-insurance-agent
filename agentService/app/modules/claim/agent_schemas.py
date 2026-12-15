"""理赔审核工作台专用契约，仅在通过 X-Agent-Key 校验的路由中使用。"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.policy.coverage import as_utc

ClaimStatus = Literal["submitted", "reviewing", "approved", "rejected", "paid"]

CLAIM_STATUSES: tuple[str, ...] = (
    "submitted",
    "reviewing",
    "approved",
    "rejected",
    "paid",
)

CLAIM_STATUS_LABELS: dict[str, str] = {
    "submitted": "已提交",
    "reviewing": "审核中",
    "approved": "已通过",
    "rejected": "已驳回",
    "paid": "已赔付",
}

# 理赔状态流转白名单：paid 为终态不可回退；rejected 可打回重审；approved 可退回审核中或直接完成赔付。
CLAIM_ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "submitted": frozenset({"submitted", "reviewing", "approved", "rejected"}),
    "reviewing": frozenset({"reviewing", "approved", "rejected"}),
    "approved": frozenset({"approved", "reviewing", "paid"}),
    "rejected": frozenset({"rejected", "reviewing"}),
    "paid": frozenset(),
}


class AgentClaimRead(BaseModel):
    """后台理赔审核视图：包含用户、保单与审核处理完整信息。"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    user_id: int
    username: str | None = None
    display_name: str | None = None
    policy_id: UUID | None = None
    policy_number: str | None = None
    product_id: int | None = None
    product_name: str | None = None
    insurer: str | None = None
    claim_number: str | None = None
    claim_type: str
    requested_amount: Decimal | None = None
    approved_amount: Decimal | None = None
    amount: Decimal | None = None  # 兼容旧版列表
    incident_at: datetime | None = None
    description: str | None = None
    status: str
    review_note: str | None = None
    submitted_at: datetime
    reviewed_at: datetime | None = None
    updated_at: datetime

    @classmethod
    def from_parts(
        cls,
        claim: Any,
        policy: Any | None,
        product: Any | None,
        user: Any | None,
    ) -> "AgentClaimRead":
        now = datetime.now(timezone.utc)
        return cls(
            id=claim.id,
            user_id=claim.user_id,
            username=user.username if user else None,
            display_name=user.display_name if user else None,
            policy_id=claim.policy_id,
            policy_number=policy.policy_number if policy else None,
            product_id=claim.product_id,
            product_name=product.name if product else None,
            insurer=product.insurer if product else None,
            claim_number=claim.claim_number,
            claim_type=claim.claim_type,
            requested_amount=claim.requested_amount,
            approved_amount=claim.approved_amount,
            amount=claim.amount,
            incident_at=as_utc(claim.incident_at) if claim.incident_at else None,
            description=claim.description,
            status=claim.status,
            review_note=getattr(claim, "review_note", None),
            submitted_at=claim.submitted_at or now,
            reviewed_at=getattr(claim, "reviewed_at", None),
            updated_at=claim.updated_at or now,
        )


class AgentClaimUpdate(BaseModel):
    """审核员提交的理赔审核结果。"""

    status: ClaimStatus
    expected_updated_at: datetime | None = Field(
        default=None, description="打开审核表单时案件的 updated_at，防止旧表单覆盖新审核"
    )
    approved_amount: Decimal | None = Field(
        default=None, ge=Decimal("0"), max_digits=14, decimal_places=2,
        validation_alias=AliasChoices("approved_amount", "amount"),
    )
    review_note: str | None = Field(default=None, max_length=2000)

    @field_validator("approved_amount", mode="before")
    @classmethod
    def normalize_amount(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @field_validator("review_note", mode="before")
    @classmethod
    def normalize_note(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @model_validator(mode="after")
    def require_note_when_rejected(self) -> "AgentClaimUpdate":
        if self.status == "rejected" and not self.review_note:
            raise ValueError("驳回理赔申请必须填写审核说明/驳回原因")
        return self
