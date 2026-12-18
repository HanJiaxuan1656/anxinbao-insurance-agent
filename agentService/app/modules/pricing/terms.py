"""试算和承保共用的投保年龄与保障期间通用规则引擎。"""

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta, timezone
from typing import Any

from app.modules.product.models import Product

from .exceptions import InvalidPricingParamsError

BUSINESS_TZ = timezone(timedelta(hours=8))
PERIOD_KEY = "coverage.coverage_period"


@dataclass(frozen=True)
class AgeLimits:
    minimum: int
    maximum: int
    min_days: int = 0
    min_months: int = 0

    def old_enough(self, birth: date, today: date) -> bool:
        if self.min_months:
            year, month = divmod(birth.month - 1 + self.min_months, 12)
            year += birth.year
            month += 1
            return today >= date(year, month, min(birth.day, monthrange(year, month)[1]))
        return (today - birth).days >= self.min_days


@dataclass(frozen=True)
class ProductTerms:
    """从数据库 product_underwriting_rules 读取的产品约束只读规则。"""

    age_min: int | None = None
    age_max: int | None = None
    min_days: int = 0
    min_months: int = 0
    amounts: tuple[int, ...] = ()
    periods: tuple[str, ...] = ()
    payments: tuple[str, ...] = ()
    occupation_options: tuple[str, ...] | None = None
    deductible: int | None = None
    match_payment: bool = False
    health_required: bool = True
    guardian_required: bool = False
    amount_label: str | None = None

    @classmethod
    def from_record(cls, rule: Any | None) -> "ProductTerms":
        if rule is None:
            return cls()
        raw_min = getattr(rule, "age_min", None)
        raw_max = getattr(rule, "age_max", None)
        raw_days = getattr(rule, "min_days", 0) or 0
        raw_months = getattr(rule, "min_months", 0) or 0
        raw_occ = getattr(rule, "occupation_options", None)
        return cls(
            age_min=int(raw_min) if raw_min is not None else None,
            age_max=int(raw_max) if raw_max is not None else None,
            min_days=max(0, int(raw_days)),
            min_months=max(0, int(raw_months)),
            amounts=tuple(int(v) for v in (rule.amounts or ())),
            periods=tuple(str(v) for v in (rule.periods or ())),
            payments=tuple(str(v) for v in (rule.payments or ())),
            occupation_options=(
                tuple(str(v) for v in raw_occ) if raw_occ is not None else None
            ),
            deductible=int(rule.deductible) if rule.deductible is not None else None,
            match_payment=bool(rule.match_payment),
            health_required=bool(rule.health_required),
            guardian_required=bool(rule.guardian_required),
            amount_label=rule.amount_label,
        )


def product_age_limits(
    product: Product,
    terms: ProductTerms | None = None,
) -> AgeLimits:
    """严格读取结构化承保规则的年龄边界，缺失或无效时显式阻断。"""
    if (
        terms is not None
        and terms.age_min is not None
        and terms.age_max is not None
        and 0 <= terms.age_min <= terms.age_max <= 105
    ):
        return AgeLimits(
            terms.age_min,
            terms.age_max,
            max(0, terms.min_days),
            max(0, terms.min_months),
        )
    raise InvalidPricingParamsError("产品投保年龄规则未配置或无效，暂无法试算，请联系客服核对")


def occupation_options(
    product: Product,
    terms: ProductTerms | None = None,
) -> tuple[str, ...]:
    """严格读取结构化承保职业规则，不再从营销文案正则或品类猜测回退。"""
    if terms is not None and terms.occupation_options is not None:
        return terms.occupation_options
    raise InvalidPricingParamsError("产品承保职业规则未配置，暂无法试算，请联系客服核对")


def default_periods(
    product: Product,
    terms: ProductTerms | None = None,
) -> tuple[str, ...]:
    """严格读取结构化保障期限，未配置时显式报错而不是按品类猜默认期。"""
    if terms is not None and terms.periods:
        return terms.periods
    raise InvalidPricingParamsError("产品未配置保障期限，暂无法试算，请联系客服核对")


def period_years(period: object, age: object) -> int | None:
    """终身返回 None。按年龄约定的期限以核保周岁计算保单周年数。"""
    if period == "lifetime":
        return None
    if isinstance(period, str):
        if re.fullmatch(r"[1-9]\d?y", period):
            return int(period[:-1])
        if re.fullmatch(r"to_[1-9]\d?", period) and type(age) is int and 0 <= age < int(period[3:]):
            return int(period[3:]) - age
    raise InvalidPricingParamsError("保障期限缺失、无效或与被保人年龄不符，请重新试算")
