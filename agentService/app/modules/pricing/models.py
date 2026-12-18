from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Integer, JSON, Numeric, String, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, CreateAtMixin, UpdateAtMixin
import app.modules.auth.models  # noqa: F401
import app.modules.product.models  # noqa: F401

_JSONType = JSON().with_variant(JSONB(), "postgresql")


class RateTableFile(Base, CreateAtMixin):
    """保险公司费率文件解析记录"""

    __tablename__ = "rate_table_files"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    product_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("products.id"), nullable=False)
    file_name: Mapped[str] = mapped_column(String(300), nullable=False)
    file_path: Mapped[str] = mapped_column(String(500), nullable=False)
    file_hash: Mapped[str | None] = mapped_column(String(64))
    parser_version: Mapped[str | None] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending", server_default="pending")
    validation_report: Mapped[dict[str, Any] | None] = mapped_column(_JSONType)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RatePlan(Base, CreateAtMixin, UpdateAtMixin):
    """产品费率计划与计费模式定义"""

    __tablename__ = "rate_plans"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    product_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("products.id"), nullable=False)
    plan_code: Mapped[str] = mapped_column(String(80), nullable=False)
    plan_name: Mapped[str] = mapped_column(String(200), nullable=False)
    rate_type: Mapped[str] = mapped_column(String(50), nullable=False)
    currency: Mapped[str] = mapped_column(String(10), nullable=False, default="CNY", server_default="CNY")
    required_params: Mapped[list[Any]] = mapped_column(_JSONType, nullable=False, default=list)
    optional_params: Mapped[list[Any]] = mapped_column(_JSONType, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active", server_default="active")


class RateTableItem(Base, CreateAtMixin):
    """费率表中的结构化费率明细"""

    __tablename__ = "rate_table_items"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    rate_file_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey("rate_table_files.id"))
    product_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("products.id"), nullable=False)
    plan_code: Mapped[str] = mapped_column(String(80), nullable=False)
    rate_type: Mapped[str] = mapped_column(String(50), nullable=False)
    age_min: Mapped[int | None] = mapped_column(Integer)
    age_max: Mapped[int | None] = mapped_column(Integer)
    gender: Mapped[str] = mapped_column(String(20), nullable=False, default="all", server_default="all")
    occupation_class: Mapped[str] = mapped_column(String(20), nullable=False, default="all", server_default="all")
    social_security: Mapped[str] = mapped_column(String(20), nullable=False, default="all", server_default="all")
    payment_period: Mapped[str | None] = mapped_column(String(50))
    coverage_period: Mapped[str | None] = mapped_column(String(50))
    coverage_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    deductible: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    dimensions: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False, default=dict)
    rate_value: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    premium: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    source_page: Mapped[int | None] = mapped_column(Integer)
    source_table: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active", server_default="active")


class ProductPricingSchema(Base, CreateAtMixin):
    """产品动态保费试算表单定义"""

    __tablename__ = "product_pricing_schemas"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    product_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("products.id"), nullable=False)
    scenario: Mapped[str] = mapped_column(String(80), nullable=False, default="premium_by_coverage")
    schema_version: Mapped[str] = mapped_column(String(80), nullable=False)
    schema_json: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False)
    schema_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft", server_default="draft")
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InsurerApiAdapter(Base, CreateAtMixin, UpdateAtMixin):
    """保险公司保费试算接口适配器配置"""

    __tablename__ = "insurer_api_adapters"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    insurer_code: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    adapter_type: Mapped[str] = mapped_column(String(40), nullable=False)
    adapter_name: Mapped[str] = mapped_column(String(120), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(500))
    auth_type: Mapped[str] = mapped_column(String(40), nullable=False, default="none", server_default="none")
    config: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active", server_default="active")


class ProductPricingBinding(Base, CreateAtMixin, UpdateAtMixin):
    """产品、试算模板与保险公司适配器的绑定"""

    __tablename__ = "product_pricing_bindings"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    product_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("products.id"), nullable=False)
    pricing_schema_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("product_pricing_schemas.id"), nullable=False
    )
    adapter_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("insurer_api_adapters.id"), nullable=False
    )
    external_product_code: Mapped[str] = mapped_column(String(120), nullable=False)
    api_code: Mapped[str] = mapped_column(String(120), nullable=False)
    field_mapping: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False, default=dict)
    response_mapping: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False, default=dict)
    mock_config: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active", server_default="active")


class PremiumQuote(Base):
    """单产品保费试算结果"""

    __tablename__ = "premium_quotes"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), index=True)
    product_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("products.id"), nullable=False)
    request_params: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False)
    total_premium: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    pricing_mode: Mapped[str] = mapped_column(String(30), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    pricing_schema_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("product_pricing_schemas.id")
    )
    schema_version: Mapped[str | None] = mapped_column(String(80))
    adapter_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("insurer_api_adapters.id")
    )
    answers: Mapped[dict[str, Any] | None] = mapped_column(_JSONType)
    external_request: Mapped[dict[str, Any] | None] = mapped_column(_JSONType)
    external_response: Mapped[dict[str, Any] | None] = mapped_column(_JSONType)


class ProductUnderwritingRule(Base, CreateAtMixin, UpdateAtMixin):
    """产品承保与试算约束规则（替代硬编码条款字典）。"""

    __tablename__ = "product_underwriting_rules"

    product_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("products.id", ondelete="CASCADE"),
        primary_key=True,
    )
    age_min: Mapped[int | None] = mapped_column(Integer)
    age_max: Mapped[int | None] = mapped_column(Integer)
    min_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    min_months: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    amounts: Mapped[list[int]] = mapped_column(_JSONType, nullable=False, default=list)
    periods: Mapped[list[str]] = mapped_column(_JSONType, nullable=False, default=list)
    payments: Mapped[list[str]] = mapped_column(_JSONType, nullable=False, default=list)
    occupation_options: Mapped[list[str] | None] = mapped_column(_JSONType, default=None)
    deductible: Mapped[int | None] = mapped_column(Integer)
    match_payment: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    health_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    guardian_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    amount_label: Mapped[str | None] = mapped_column(String(120))
