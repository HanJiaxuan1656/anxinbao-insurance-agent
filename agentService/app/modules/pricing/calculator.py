"""保费试算策略实现：费率表匹配、Mock 规则计算与演示公式插值。"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.modules.pricing.exceptions import InvalidPricingParamsError
from app.modules.pricing.models import (
    InsurerApiAdapter,
    ProductPricingBinding,
    RatePlan,
    RateTableItem,
)
from app.modules.pricing.schema_builder import (
    format_money_label,
    parse_occupation_range,
    resolve_field_options,
    validate_and_normalize_answers,
)
from app.modules.pricing.schemas import (
    PricingMode,
    PricingSchemaRead,
    QuoteBreakdownItem,
)
from app.modules.pricing.terms import PERIOD_KEY, period_years
from app.modules.product.models import Product

_DEFAULT_PAYMENT_PERIOD_FACTOR: dict[str, tuple[str, float]] = {
    "3y": ("3年交系数", 4.00),
    "5y": ("5年交系数", 2.95),
    "10y": ("10年交系数", 1.65),
    "15y": ("15年交系数", 1.25),
    "20y": ("20年交系数", 1.00),
    "30y": ("30年交系数", 0.78),
    "annual": ("年交系数", 1.00),
}

_DEFAULT_COVERAGE_PERIOD_FACTOR: dict[str, tuple[str, float]] = {
    "to_70": ("保障至70岁系数", 0.76),
    "lifetime": ("保障终身系数", 1.00),
    "1y": ("1年期系数", 1.00),
}


@dataclass(frozen=True)
class QuoteCalculationOutcome:
    total_premium: Decimal
    pricing_mode: PricingMode
    breakdown: list[QuoteBreakdownItem]
    mode_description: str
    notes: list[str]
    adapter_id: Any = None
    external_request: dict[str, Any] | None = None
    external_response: dict[str, Any] | None = None


def round_money(value: Decimal | float | int) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _normalize_occupation_token(value: Any) -> str:
    return str(value).strip()


def _matches_rate_item(item: RateTableItem, answers: dict[str, Any]) -> tuple[bool, int]:
    """返回 (是否匹配, 精确度得分)。"""
    score = 0

    age = answers.get("insured.age")
    if item.age_min is not None or item.age_max is not None:
        if age is None:
            return False, 0
        if item.age_min is not None and age < item.age_min:
            return False, 0
        if item.age_max is not None and age > item.age_max:
            return False, 0
        score += 2 if item.age_min == item.age_max else 1

    gender = answers.get("insured.gender")
    if item.gender and item.gender not in {"all", "unisex"}:
        if gender != item.gender:
            return False, 0
        score += 1

    occ = answers.get("insured.occupation_class")
    if item.occupation_class and item.occupation_class != "all":
        if occ is None:
            return False, 0
        occ_str = _normalize_occupation_token(occ)
        item_occ = item.occupation_class.strip()
        if occ_str == item_occ:
            score += 2
        else:
            item_range = parse_occupation_range(item_occ)
            occ_range = parse_occupation_range(occ_str)
            if item_range is None or occ_range is None:
                return False, 0
            if not (item_range[0] <= occ_range[0] <= occ_range[1] <= item_range[1]):
                return False, 0
            score += 1

    ss = answers.get("insured.social_security")
    if item.social_security and item.social_security != "all":
        if ss != item.social_security:
            return False, 0
        score += 1

    pay_period = answers.get("coverage.payment_period")
    if item.payment_period and item.payment_period not in {"all", "annual"}:
        if pay_period != item.payment_period:
            return False, 0
        score += 1

    cov_period = answers.get("coverage.coverage_period")
    if item.coverage_period and item.coverage_period != "all":
        if cov_period != item.coverage_period:
            return False, 0
        score += 1

    deductible = answers.get("coverage.deductible")
    if item.deductible is not None:
        if deductible is None or Decimal(str(deductible)) != item.deductible:
            return False, 0
        score += 1

    cov_amount = answers.get("coverage.coverage_amount")
    if item.coverage_amount is not None:
        if cov_amount is None or Decimal(str(cov_amount)) != item.coverage_amount:
            return False, 0
        score += 1

    return True, score


def try_calculate_from_rate_table(
    rate_plans: list[RatePlan],
    rate_items: list[RateTableItem],
    answers: dict[str, Any],
) -> QuoteCalculationOutcome | None:
    plan_code = str(answers.get("plan_code") or "standard")
    active_plan = next(
        (plan for plan in rate_plans if plan.status == "active" and plan.plan_code == plan_code),
        None,
    )
    if active_plan is None:
        return None

    candidates: list[tuple[int, RateTableItem]] = []
    for item in rate_items:
        if item.status != "active" or item.plan_code != plan_code:
            continue
        matched, score = _matches_rate_item(item, answers)
        if matched:
            candidates.append((score, item))

    if not candidates:
        return None

    candidates.sort(key=lambda pair: pair[0], reverse=True)
    best_item = candidates[0][1]
    rate_type = best_item.rate_type or active_plan.rate_type

    cov_amount = Decimal(str(answers.get("coverage.coverage_amount") or 0))
    breakdown: list[QuoteBreakdownItem] = [
        QuoteBreakdownItem(label="费率计划", value=active_plan.plan_name),
    ]
    if best_item.source_table:
        breakdown.append(QuoteBreakdownItem(label="命中费率表项", value=best_item.source_table))

    total: Decimal | None = None
    if rate_type in {"fixed_plan_premium", "age_band_plan_premium", "coverage_amount_matrix"}:
        if best_item.premium is not None:
            total = round_money(best_item.premium)
            breakdown.append(QuoteBreakdownItem(label="标准档位保费", value=f"¥{total}", amount=total))
        elif best_item.rate_value is not None:
            total = round_money(best_item.rate_value)
            breakdown.append(QuoteBreakdownItem(label="标准档位费率", value=f"¥{total}", amount=total))
    elif rate_type == "per_1000_sum_assured" and best_item.rate_value is not None and cov_amount > 0:
        units = cov_amount / Decimal("1000")
        total = round_money(units * best_item.rate_value)
        breakdown.append(
            QuoteBreakdownItem(
                label="每千元保额费率",
                value=f"¥{best_item.rate_value} × {int(units)} 份",
                amount=total,
            )
        )
    elif rate_type in {"per_10000_sum_assured", "rider_rate"} and best_item.rate_value is not None and cov_amount > 0:
        units = cov_amount / Decimal("10000")
        total = round_money(units * best_item.rate_value)
        breakdown.append(
            QuoteBreakdownItem(
                label="每万元保额费率",
                value=f"¥{best_item.rate_value} × {units:.1f} 万元",
                amount=total,
            )
        )

    if total is None:
        return None

    return QuoteCalculationOutcome(
        total_premium=total,
        pricing_mode="table",
        breakdown=breakdown,
        mode_description="基于产品结构化费率表精准查表试算",
        notes=["试算结果来自产品费率明细表，有效期 24 小时，最终承保保费以核保结论与正式保单为准。"],
    )


def _lookup_range_factor(items: list[dict[str, Any]] | None, value: int | float | None) -> float:
    if not items or value is None:
        return 1.0
    for item in items:
        low = item.get("min")
        high = item.get("max")
        if (low is None or value >= low) and (high is None or value <= high):
            return float(item.get("factor", 1.0))
    return 1.0


def try_calculate_from_binding(
    binding: ProductPricingBinding | None,
    adapter: InsurerApiAdapter | None,
    answers: dict[str, Any],
) -> QuoteCalculationOutcome | None:
    if binding is None or adapter is None:
        return None
    if binding.status != "active" or adapter.status != "active":
        return None
    if adapter.adapter_type != "mock":
        return None

    cfg = dict(binding.mock_config or {})
    base_map: dict[str, Any] = cfg.get("base_premium_by_plan") or {}
    plan_code = str(answers.get("plan_code") or "")
    if plan_code not in base_map:
        return None
    base_premium = float(base_map[plan_code])

    breakdown: list[QuoteBreakdownItem] = [
        QuoteBreakdownItem(label="基础计划保费", value=plan_code or "标准计划", amount=round_money(base_premium)),
    ]
    total = Decimal(str(base_premium))

    age = answers.get("insured.age")
    if cfg.get("age_factor") and age is not None:
        age_factor = _lookup_range_factor(cfg["age_factor"], age)
        total *= Decimal(str(age_factor))
        breakdown.append(QuoteBreakdownItem(label="年龄风险系数", value=f"{age} 岁", factor=age_factor))

    gender = answers.get("insured.gender")
    if cfg.get("gender_factor") and gender in cfg["gender_factor"]:
        gender_factor = float(cfg["gender_factor"][gender])
        total *= Decimal(str(gender_factor))
        gender_label = "男" if gender == "male" else "女"
        breakdown.append(QuoteBreakdownItem(label="性别系数", value=gender_label, factor=gender_factor))

    ss = answers.get("insured.social_security")
    if cfg.get("social_security_factor") and ss in cfg["social_security_factor"]:
        ss_factor = float(cfg["social_security_factor"][ss])
        total *= Decimal(str(ss_factor))
        breakdown.append(QuoteBreakdownItem(label="社保系数", value="有社保" if ss == "yes" else "无社保", factor=ss_factor))

    occ = answers.get("insured.occupation_class")
    if cfg.get("occupation_factor") and occ is not None:
        occ_key = str(occ)
        if occ_key in cfg["occupation_factor"]:
            occ_factor = float(cfg["occupation_factor"][occ_key])
            total *= Decimal(str(occ_factor))
            breakdown.append(QuoteBreakdownItem(label="职业风险系数", value=f"{occ_key}类", factor=occ_factor))

    deductible = answers.get("coverage.deductible")
    if cfg.get("deductible_factor") and deductible is not None:
        ded_key = str(int(deductible)) if float(deductible).is_integer() else str(deductible)
        if ded_key in cfg["deductible_factor"]:
            ded_factor = float(cfg["deductible_factor"][ded_key])
            total *= Decimal(str(ded_factor))
            breakdown.append(QuoteBreakdownItem(label="免赔额系数", value=format_money_label(deductible), factor=ded_factor))

    cov_amount = answers.get("coverage.coverage_amount")
    cov_unit = cfg.get("coverage_unit")
    if cfg.get("coverage_factor_enabled") and cov_amount is not None and cov_unit:
        cov_ratio = float(cov_amount) / float(cov_unit)
        total *= Decimal(str(cov_ratio))
        breakdown.append(QuoteBreakdownItem(label="保额倍数系数", value=format_money_label(cov_amount), factor=round(cov_ratio, 4)))

    pay_period = answers.get("coverage.payment_period")
    if pay_period is not None:
        pay_map = cfg.get("payment_period_factor") or {}
        if pay_period in pay_map:
            pay_factor = float(pay_map[pay_period])
            pay_label = f"{pay_period} 缴费"
        elif pay_period in _DEFAULT_PAYMENT_PERIOD_FACTOR:
            pay_label, pay_factor = _DEFAULT_PAYMENT_PERIOD_FACTOR[pay_period]
        else:
            pay_label, pay_factor = str(pay_period), 1.0
        total *= Decimal(str(pay_factor))
        breakdown.append(QuoteBreakdownItem(label="缴费期限折算", value=pay_label, factor=pay_factor))

    cov_period = answers.get("coverage.coverage_period")
    if cov_period is not None:
        cov_p_map = cfg.get("coverage_period_factor") or {}
        if cov_period in cov_p_map:
            cp_factor = float(cov_p_map[cov_period])
            cp_label = str(cov_period)
        elif cov_period in _DEFAULT_COVERAGE_PERIOD_FACTOR:
            cp_label, cp_factor = _DEFAULT_COVERAGE_PERIOD_FACTOR[cov_period]
        else:
            cp_label, cp_factor = str(cov_period), 1.0
        if cp_factor != 1.0:
            total *= Decimal(str(cp_factor))
            breakdown.append(QuoteBreakdownItem(label="保障期限折算", value=cp_label, factor=cp_factor))

    final_premium = max(round_money(total), Decimal("1.00"))
    external_request = {
        field_map_val: answers[internal_key]
        for internal_key, field_map_val in (binding.field_mapping or {}).items()
        if internal_key in answers
    }
    external_response = {
        "external_product_code": binding.external_product_code,
        "api_code": binding.api_code,
        "total_premium": float(final_premium),
        "currency": "CNY",
    }
    return QuoteCalculationOutcome(
        total_premium=final_premium,
        pricing_mode="mock_adapter",
        breakdown=breakdown,
        mode_description=f"基于 {adapter.adapter_name}（Mock 规则模型）试算",
        notes=["试算结果通过保司适配器规则引擎实时计算，有效期 24 小时，实际费率以正式核保出单为准。"],
        adapter_id=adapter.id,
        external_request=external_request,
        external_response=external_response,
    )


def default_period_combination(schema: PricingSchemaRead, answers: dict) -> dict:
    def choices(key):
        field = next((f for f in schema.fields if f.key == key), None)
        if not field:
            return [None]
        return list(dict.fromkeys([answers.get(key), *(
            opt.value for opt in resolve_field_options(field, schema.plan_options)
        )]))

    payment = "coverage.payment_period"
    for period in choices(PERIOD_KEY):
        for pay in choices(payment):
            try:
                return validate_and_normalize_answers(schema, {**answers, PERIOD_KEY: period, payment: pay})
            except InvalidPricingParamsError:
                continue
    raise InvalidPricingParamsError("没有符合画像的试算组合")


def _age_factor(age: int) -> float:
    return next(factor for limit, factor in (
        (17, 0.85), (30, 1.0), (45, 1.38), (60, 2.05), (105, 2.75)
    ) if age <= limit)


def calculate_demo_formula(
    product: Product, schema: PricingSchemaRead, answers: dict[str, Any],
) -> QuoteCalculationOutcome:
    """以本产品可选档位为基准，按相对系数在演示价格区间内插值。"""
    defaults = {"medical": 260, "critical_illness": 620, "life": 1200, "accident": 150}
    base = product.min_premium or Decimal(defaults.get(product.category, 300))
    if base <= 0 or (product.max_premium is not None and product.max_premium < base):
        raise InvalidPricingParamsError("产品参考保费区间无效，请联系管理员核对")
    breakdown = [QuoteBreakdownItem(label="产品参考起价", value=product.name, amount=base)]
    relative = Decimal(1)
    age = answers["insured.age"]

    def factor(key: str, value: Any) -> float:
        if key == "plan_code":
            return {"basic": 1, "standard": 1, "classic": 1.35, "plus": 1.45, "premium": 1.8}.get(value, 1.15)
        if key == "insured.age":
            return _age_factor(value)
        if key == "insured.gender":
            return 1.08 if value == "male" else 1
        if key == "insured.social_security":
            return 1.35 if value == "no" else 1
        if key == "insured.occupation_class" and product.category == "accident":
            return 1.65 if "5" in str(value) or "6" in str(value) else (1.25 if str(value) == "4" else 1)
        if key == "coverage.deductible":
            return 1.55 if float(value) == 0 else 1
        if key == "coverage.coverage_amount":
            return float(value)
        if key == "coverage.payment_period":
            if value.startswith("to_"):
                value = f"{period_years(value, age)}y"
            return _DEFAULT_PAYMENT_PERIOD_FACTOR.get(value, ("", 1))[1]
        if key == PERIOD_KEY and product.category == "critical_illness":
            return _DEFAULT_COVERAGE_PERIOD_FACTOR.get(value, ("", 1))[1]
        return 1

    for field in schema.fields:
        key = field.key
        if key not in answers:
            continue
        selected = answers[key]
        options = resolve_field_options(field, schema.plan_options)
        choices = [opt.value for opt in options]
        if key == "insured.age":
            choices = [int(field.min or 0)]
        if key == "coverage.payment_period":
            choices = [v for v in choices if not v.startswith("to_") or int(v[3:]) > age]
        # 固定档位自身就是基准，例如航空意外 800 万和门诊 2 万均为 ×1。
        lowest = min(factor(key, v) for v in [selected, *choices])
        if lowest <= 0:
            raise InvalidPricingParamsError("保额档位必须为正数")
        ratio = factor(key, selected) / lowest
        if key == "coverage.coverage_amount" and product.category == "medical":
            ratio = 1 + (ratio - 1) * 0.25
        multiplier = round(ratio, 6)
        relative *= Decimal(str(multiplier))
        label = next((opt.label for opt in options if opt.value == selected), str(selected))
        breakdown.append(QuoteBreakdownItem(label=field.label, value=label, factor=multiplier))

    # 起价对应基础组合。随着附加系数增大，增量平滑趋近区间宽度，保留档位差异。
    extra = base * (relative - 1)
    if product.max_premium is not None and extra:
        span = product.max_premium - base
        extra = span * extra / (span + extra)
        breakdown.append(QuoteBreakdownItem(
            label="区间折算后加费", value=f"参考上限 ¥{product.max_premium}", amount=round_money(extra),
        ))
    return QuoteCalculationOutcome(
        total_premium=round_money(base + extra),
        pricing_mode="demo_formula",
        breakdown=breakdown,
        mode_description="按本产品可选档位和参考年保费估算",
        notes=["系数相对本产品基础档位计算。有参考上限时，加费按区间宽度折算。仅供演示，有效期 24 小时。"],
    )
