from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from app.modules.pricing.exceptions import InvalidPricingParamsError
from app.modules.pricing.models import (
    InsurerApiAdapter,
    ProductPricingBinding,
    ProductPricingSchema,
    RatePlan,
    RateTableItem,
)
from app.modules.pricing.schemas import (
    PricingField,
    PricingFieldOption,
    PricingMode,
    PricingSchemaRead,
    QuoteBreakdownItem,
)
from app.modules.pricing.terms import (
    PERIOD_KEY, default_periods, occupation_options, period_years, product_age_limits, product_terms,
)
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


def _period_options(periods: tuple[str, ...]) -> list[dict[str, str]]:
    def label(value: str) -> str:
        if value == "lifetime":
            return "终身"
        if value.startswith("to_"):
            return f"至{value[3:]}周岁"
        return f"{value[:-1]}年"

    return [{"value": value, "label": label(value)} for value in periods]


def _coverage_field(product: Product) -> PricingField:
    periods = default_periods(product)
    return PricingField(
        key=PERIOD_KEY, label="保障期限", type="select", options=_period_options(periods),
        default=periods[0] if len(periods) == 1 else None,
    )


def _pick_default_age(age_min: int, age_max: int) -> int:
    if age_max <= 17:
        return min(max(age_min, 5), age_max)
    if age_min >= 50:
        return min(max(age_min, 55), age_max)
    return min(max(age_min, 30), age_max)


def _format_money_label(amount: int | float) -> str:
    value = int(amount)
    if value == 0:
        return "0 元"
    if value >= 10000 and value % 10000 == 0:
        return f"{value // 10000} 万元"
    return f"{value:,} 元"


def _resolve_field_options(
    field: PricingField,
    plan_options: list[PricingFieldOption],
) -> list[PricingFieldOption]:
    if field.options_ref == "plan_options":
        return list(plan_options)
    resolved: list[PricingFieldOption] = []
    for raw in field.options or []:
        if isinstance(raw, dict) and "value" in raw:
            resolved.append(
                PricingFieldOption(
                    value=raw["value"],
                    label=str(raw.get("label", raw["value"])),
                    description=raw.get("description"),
                )
            )
        elif isinstance(raw, (int, float)):
            label = _format_money_label(raw) if field.type == "money" else str(raw)
            resolved.append(PricingFieldOption(value=raw, label=label))
        else:
            resolved.append(PricingFieldOption(value=str(raw), label=str(raw)))
    return resolved


def compute_default_answers(
    fields: list[PricingField],
    plan_options: list[PricingFieldOption],
) -> dict[str, Any]:
    defaults: dict[str, Any] = {}
    for field in fields:
        if field.default is not None:
            defaults[field.key] = field.default
            continue
        if field.type == "integer":
            age_min = int(field.min) if field.min is not None else 0
            age_max = int(field.max) if field.max is not None else 70
            defaults[field.key] = _pick_default_age(age_min, age_max)
            continue
        options = _resolve_field_options(field, plan_options)
        if options:
            if field.key == "coverage.coverage_amount" and len(options) >= 2:
                defaults[field.key] = options[1].value
            elif field.key == "coverage.payment_period":
                preferred = next((opt.value for opt in options if opt.value == "20y"), None)
                defaults[field.key] = preferred if preferred is not None else options[0].value
            elif field.key == "coverage.deductible":
                preferred = next((opt.value for opt in options if str(opt.value) == "10000"), None)
                defaults[field.key] = preferred if preferred is not None else options[0].value
            else:
                defaults[field.key] = options[0].value
    return defaults


def _apply_product_terms(product: Product, schema: PricingSchemaRead) -> PricingSchemaRead:
    """展示和校验共用同一组字段。专属模板只能进一步缩小条款规定的范围。"""
    terms = product_terms(product)
    fields = {field.key: field for field in schema.fields}

    def restrict(key: str, options: list[Any], label: str, field_type: str = 'select') -> None:
        field = fields.get(key)
        if field is None:
            field = PricingField(key=key, label=label, type=field_type)
            schema.fields.append(field)
            fields[key] = field
        elif schema.source == 'configured' and field.options:
            allowed = _resolve_field_options(field, schema.plan_options)
            if key == 'insured.occupation_class':
                ranges = [_parse_occupation_range(str(opt.value)) for opt in allowed]
                options = [o for o in options if any(
                    r and r[0] <= int(o['value']) <= r[1] for r in ranges
                )]
            else:
                values = {opt.value for opt in allowed}
                options = [o for o in options if (o['value'] if isinstance(o, dict) else o) in values]
        if not options:
            raise InvalidPricingParamsError(f'产品条款与模板的{label}不一致，请联系客服核对')
        field.options, field.required, field.label = options, True, label
        field.options_ref = None
        if field.default not in [o['value'] if isinstance(o, dict) else o for o in options]:
            field.default = None

    if terms.amounts:
        amount = fields.get('coverage.coverage_amount')
        label = terms.amount_label or (amount.label if amount else '基本保险金额')
        restrict('coverage.coverage_amount', list(terms.amounts), label, 'money')
    if terms.deductible is not None:
        restrict('coverage.deductible', [terms.deductible], '免赔额', 'money')
    if terms.payments:
        restrict('coverage.payment_period', _period_options(terms.payments), '缴费年限')
    if terms.periods:
        restrict(PERIOD_KEY, _period_options(terms.periods), '保障期限')
    classes = occupation_options(product)
    if classes and all(c.isdigit() for c in classes):
        restrict('insured.occupation_class', [{'value': c, 'label': f'{c}类'} for c in classes], '承保职业')
    if terms.match_payment:
        schema.rules.append({'type': 'payment_matches_coverage'})
    schema.health_disclosure_required = terms.health_required
    schema.guardian_required = terms.guardian_required
    defaults = compute_default_answers(schema.fields, schema.plan_options)
    pay_key = 'coverage.payment_period'
    if terms.match_payment:
        defaults[pay_key] = defaults[PERIOD_KEY]
    elif pay_key in defaults and defaults.get(PERIOD_KEY) != 'lifetime':
        years = period_years(defaults.get(PERIOD_KEY), defaults.get('insured.age'))
        if years and defaults[pay_key] != 'annual' and period_years(defaults[pay_key], defaults['insured.age']) > years:
            choices = _resolve_field_options(fields[pay_key], schema.plan_options)
            defaults[pay_key] = next((o.value for o in choices if period_years(o.value, defaults['insured.age']) <= years), None)
    schema.default_answers = defaults
    return schema


def build_schema_read(
    product: Product, schema_orm: ProductPricingSchema | None, *, scenario: str = 'premium_by_coverage',
) -> PricingSchemaRead:
    if schema_orm is None and scenario != 'premium_by_coverage':
        raise InvalidPricingParamsError('当前产品未配置该试算场景，请选择按保额试算')
    schema = _build_schema(product, schema_orm, scenario=scenario)
    return _apply_product_terms(product, schema)


def _build_schema(
    product: Product,
    schema_orm: ProductPricingSchema | None,
    *,
    scenario: str = "premium_by_coverage",
) -> PricingSchemaRead:
    if schema_orm is not None:
        raw_json = dict(schema_orm.schema_json or {})
        raw_plan_options = raw_json.get("plan_options") or []
        plan_options = [
            PricingFieldOption.model_validate(opt)
            for opt in raw_plan_options
            if isinstance(opt, dict) and "value" in opt
        ]
        fields = [
            PricingField.model_validate(field)
            for field in (raw_json.get("fields") or [])
            if isinstance(field, dict) and "key" in field
        ]
        # 专属模板可能比产品投保范围更宽，页面和报价接口都只接受交集。
        limits = product_age_limits(product)
        for field in fields:
            if field.key == "insured.age":
                field.min = max(limits.minimum, field.min if field.min is not None else 0)
                field.max = min(limits.maximum, field.max if field.max is not None else 105)
                if field.min > field.max:
                    raise InvalidPricingParamsError("试算模板与产品投保年龄范围不符，请联系客服核对")
                if field.default is not None and not field.min <= field.default <= field.max:
                    field.default = None
        if not any(field.key == PERIOD_KEY for field in fields):
            fields.append(_coverage_field(product))
        return PricingSchemaRead(
            product_id=product.id,
            product_name=product.name,
            category=product.category,
            insurer=product.insurer,
            scenario=schema_orm.scenario,
            schema_id=schema_orm.id,
            schema_version=schema_orm.schema_version,
            source="configured",
            title=str(raw_json.get("title") or f"{product.name}保费试算"),
            fields=fields,
            plan_options=plan_options,
            rules=list(raw_json.get("rules") or []),
        )

    return _build_default_schema_for_product(product, scenario=scenario)


def _build_default_schema_for_product(
    product: Product,
    *,
    scenario: str,
) -> PricingSchemaRead:
    limits = product_age_limits(product)
    age_min, age_max = limits.minimum, limits.maximum
    category = product.category

    if category == "medical":
        plan_options = [
            PricingFieldOption(value="standard", label="标准版", description="基础住院与特药医疗保障"),
            PricingFieldOption(value="plus", label="升级版", description="含更优免赔与院外特药升级"),
        ]
        fields = [
            PricingField(key="plan_code", label="保障计划", type="plan_select", required=True, options_ref="plan_options"),
            PricingField(key="insured.age", label="被保人年龄", type="integer", required=True, min=age_min, max=age_max),
            PricingField(
                key="insured.social_security",
                label="是否有社保",
                type="select",
                required=True,
                options=[{"value": "yes", "label": "有"}, {"value": "no", "label": "无"}],
            ),
            PricingField(
                key="coverage.deductible",
                label="免赔额",
                type="money",
                required=True,
                options=[0, 10000],
            ),
            PricingField(
                key="coverage.coverage_amount",
                label="一般医疗保额",
                type="money",
                required=True,
                options=[1000000, 2000000, 3000000],
            ),
        ]
    elif category == "critical_illness":
        plan_options = [
            PricingFieldOption(value="basic", label="基础责任", description="核心重疾与中轻症保障"),
            PricingFieldOption(value="classic", label="经典责任", description="均衡性价比配置"),
            PricingFieldOption(value="premium", label="尊享责任", description="含高额额外赔与可选责任"),
        ]
        fields = [
            PricingField(key="plan_code", label="保障计划", type="plan_select", required=True, options_ref="plan_options"),
            PricingField(key="insured.age", label="被保人年龄", type="integer", required=True, min=age_min, max=age_max),
            PricingField(
                key="insured.gender",
                label="被保人性别",
                type="select",
                required=True,
                options=[{"value": "male", "label": "男"}, {"value": "female", "label": "女"}],
            ),
            PricingField(
                key="coverage.coverage_amount",
                label="基本保险金额",
                type="money",
                required=True,
                options=[300000, 500000, 1000000],
            ),
            PricingField(
                key="coverage.payment_period",
                label="缴费年限",
                type="select",
                required=True,
                options=[
                    {"value": "10y", "label": "10年"},
                    {"value": "20y", "label": "20年"},
                    {"value": "30y", "label": "30年"},
                ],
            ),
        ]
    elif category == "life":
        plan_options = [
            PricingFieldOption(value="standard", label="标准版", description="基础身故/生存保障"),
            PricingFieldOption(value="plus", label="优享版", description="更高保额递增或期交配置"),
        ]
        fields = [
            PricingField(key="plan_code", label="保障计划", type="plan_select", required=True, options_ref="plan_options"),
            PricingField(key="insured.age", label="被保人年龄", type="integer", required=True, min=age_min, max=age_max),
            PricingField(
                key="insured.gender",
                label="被保人性别",
                type="select",
                required=True,
                options=[{"value": "male", "label": "男"}, {"value": "female", "label": "女"}],
            ),
            PricingField(
                key="coverage.coverage_amount",
                label="基本保险金额",
                type="money",
                required=True,
                options=[500000, 1000000, 2000000],
            ),
            PricingField(
                key="coverage.payment_period",
                label="缴费年限",
                type="select",
                required=True,
                options=[
                    {"value": "5y", "label": "5年"},
                    {"value": "10y", "label": "10年"},
                    {"value": "20y", "label": "20年"},
                ],
            ),
        ]
    else:  # accident
        plan_options = [
            PricingFieldOption(value="basic", label="基础版", description="低保费日常意外保障"),
            PricingFieldOption(value="classic", label="经典版", description="均衡意外伤害与医疗"),
            PricingFieldOption(value="premium", label="尊享版", description="高保额全场景意外保障"),
        ]
        occ_options = [{'value': c, 'label': f'{c}类'} for c in occupation_options(product)]
        fields = [
            PricingField(key="plan_code", label="保障计划", type="plan_select", required=True, options_ref="plan_options"),
            PricingField(key="insured.age", label="被保人年龄", type="integer", required=True, min=age_min, max=age_max),
            PricingField(
                key="insured.occupation_class",
                label="承保职业",
                type="select",
                required=True,
                options=occ_options,
            ),
            PricingField(
                key="coverage.coverage_amount",
                label="意外身故/伤残保额",
                type="money",
                required=True,
                options=[300000, 500000, 1000000],
            ),
        ]

    fields.append(_coverage_field(product))
    return PricingSchemaRead(
        product_id=product.id,
        product_name=product.name,
        category=product.category,
        insurer=product.insurer,
        scenario=scenario,
        schema_id=None,
        schema_version="category_default.v3",
        source="category_default",
        title=f"{product.name}保费试算",
        fields=fields,
        plan_options=plan_options,
        rules=[],
    )


def validate_and_normalize_answers(
    schema: PricingSchemaRead,
    raw_answers: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(raw_answers, dict):
        raise InvalidPricingParamsError("试算参数 answers 必须为 JSON 对象")

    normalized: dict[str, Any] = {}
    errors: list[str] = []

    for field in schema.fields:
        raw_val = raw_answers.get(field.key)
        # 旧版一年期试算请求未传保障期限，仅单一固定期限允许自动补齐。
        if field.key == PERIOD_KEY and field.key not in raw_answers and len(field.options or []) == 1:
            raw_val = field.default
        is_missing = raw_val is None or (isinstance(raw_val, str) and not raw_val.strip())
        if is_missing:
            if field.required:
                errors.append(f"缺少必填参数「{field.label}」（{field.key}）")
            continue

        if field.type == "integer":
            if isinstance(raw_val, bool):
                errors.append(f"参数「{field.label}」必须为整数")
                continue
            try:
                num = int(raw_val)
                if isinstance(raw_val, float) and raw_val != num:
                    raise ValueError
            except (TypeError, ValueError):
                errors.append(f"参数「{field.label}」必须为整数")
                continue
            if field.min is not None and num < field.min:
                errors.append(f"参数「{field.label}」不能小于 {int(field.min)}")
                continue
            if field.max is not None and num > field.max:
                errors.append(f"参数「{field.label}」不能大于 {int(field.max)}")
                continue
            normalized[field.key] = num
            continue

        options = _resolve_field_options(field, schema.plan_options)
        if field.type == "money":
            if isinstance(raw_val, bool):
                errors.append(f"参数「{field.label}」必须为金额数值")
                continue
            try:
                amount_val = float(raw_val)
            except (TypeError, ValueError):
                errors.append(f"参数「{field.label}」必须为有效金额")
                continue
            if options:
                matched = next(
                    (opt.value for opt in options if float(opt.value) == amount_val),
                    None,
                )
                if matched is None:
                    allowed = ", ".join(opt.label for opt in options)
                    errors.append(f"参数「{field.label}」不在可选档位内（可选：{allowed}）")
                    continue
                normalized[field.key] = matched
            else:
                if amount_val < 0:
                    errors.append(f"参数「{field.label}」不能为负数")
                    continue
                normalized[field.key] = int(amount_val) if amount_val.is_integer() else amount_val
            continue

        # select / plan_select
        str_val = str(raw_val).strip()
        if options:
            matched = next(
                (opt.value for opt in options if str(opt.value) == str_val),
                None,
            )
            if matched is None:
                allowed = ", ".join(f"{opt.value}({opt.label})" for opt in options)
                errors.append(f"参数「{field.label}」取值无效（可选：{allowed}）")
                continue
            normalized[field.key] = matched
        else:
            normalized[field.key] = str_val

    if errors:
        raise InvalidPricingParamsError("；".join(errors))
    age = normalized.get('insured.age')
    years = period_years(normalized.get(PERIOD_KEY), age)
    payment = normalized.get('coverage.payment_period')
    if years is not None and payment and payment != 'annual':
        pay_years = period_years(payment, age)
        if any(rule.get('type') == 'payment_matches_coverage' for rule in schema.rules):
            if pay_years != years:
                raise InvalidPricingParamsError('该产品缴费期间必须与保障期间一致')
        elif pay_years is None or pay_years > years:
            raise InvalidPricingParamsError('缴费年限不能超过保障期间')
    return normalized


def _normalize_occupation_token(value: Any) -> str:
    return str(value).strip()


def _parse_occupation_range(token: str) -> tuple[int, int] | None:
    cleaned = token.strip()
    if cleaned.isdigit():
        val = int(cleaned)
        return val, val
    if "-" in cleaned:
        low_raw, high_raw = cleaned.split("-", 1)
        low_str, high_str = low_raw.strip(), high_raw.strip()
        if low_str.isdigit() and high_str.isdigit():
            low_val, high_val = int(low_str), int(high_str)
            if low_val <= high_val:
                return low_val, high_val
    return None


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
            item_range = _parse_occupation_range(item_occ)
            occ_range = _parse_occupation_range(occ_str)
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
            breakdown.append(QuoteBreakdownItem(label="免赔额系数", value=_format_money_label(deductible), factor=ded_factor))

    cov_amount = answers.get("coverage.coverage_amount")
    cov_unit = cfg.get("coverage_unit")
    if cfg.get("coverage_factor_enabled") and cov_amount is not None and cov_unit:
        cov_ratio = float(cov_amount) / float(cov_unit)
        total *= Decimal(str(cov_ratio))
        breakdown.append(QuoteBreakdownItem(label="保额倍数系数", value=_format_money_label(cov_amount), factor=round(cov_ratio, 4)))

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


def calculate_demo_formula(
    product: Product,
    schema: PricingSchemaRead,
    answers: dict[str, Any],
) -> QuoteCalculationOutcome:
    """当费率表与适配器绑定尚未覆盖该产品/参数组合时，使用可解释参考公式兜底估算。"""
    category_defaults = {
        "medical": Decimal("260.00"),
        "critical_illness": Decimal("620.00"),
        "life": Decimal("1200.00"),
        "accident": Decimal("150.00"),
    }
    anchor = (
        round_money(product.min_premium)
        if product.min_premium is not None and product.min_premium > 0
        else category_defaults.get(product.category, Decimal("300.00"))
    )

    plan_code = str(answers.get("plan_code") or "standard")
    plan_factors = {
        "basic": 1.0,
        "standard": 1.0,
        "classic": 1.35,
        "plus": 1.45,
        "premium": 1.80,
    }
    plan_factor = plan_factors.get(plan_code, 1.15)
    plan_label = next(
        (opt.label for opt in schema.plan_options if str(opt.value) == plan_code),
        plan_code,
    )

    total = anchor * Decimal(str(plan_factor))
    breakdown: list[QuoteBreakdownItem] = [
        QuoteBreakdownItem(label="产品参考基数", value=f"¥{anchor}", amount=anchor),
        QuoteBreakdownItem(label="保障计划系数", value=plan_label, factor=plan_factor),
    ]

    age = answers.get("insured.age")
    if age is not None:
        if age <= 17:
            age_factor = 0.85
        elif age <= 30:
            age_factor = 1.00
        elif age <= 45:
            age_factor = 1.38
        elif age <= 60:
            age_factor = 2.05
        else:
            age_factor = 2.75
        total *= Decimal(str(age_factor))
        breakdown.append(QuoteBreakdownItem(label="年龄费率系数", value=f"{age} 岁", factor=age_factor))

    gender = answers.get("insured.gender")
    if gender in {"male", "female"}:
        g_factor = 1.08 if gender == "male" else 1.00
        total *= Decimal(str(g_factor))
        breakdown.append(QuoteBreakdownItem(label="性别系数", value="男" if gender == "male" else "女", factor=g_factor))

    ss = answers.get("insured.social_security")
    if ss in {"yes", "no"}:
        ss_factor = 1.00 if ss == "yes" else 1.35
        total *= Decimal(str(ss_factor))
        breakdown.append(QuoteBreakdownItem(label="社保状态系数", value="有社保" if ss == "yes" else "无社保", factor=ss_factor))

    occ = answers.get("insured.occupation_class")
    if occ is not None and product.category == "accident":
        occ_str = str(occ)
        occ_factor = 1.65 if ("5" in occ_str or "6" in occ_str) else (1.25 if occ_str == "4" else 1.00)
        total *= Decimal(str(occ_factor))
        breakdown.append(QuoteBreakdownItem(label="职业类别系数", value=f"{occ_str}类", factor=occ_factor))

    deductible = answers.get("coverage.deductible")
    if deductible is not None:
        ded_factor = 1.55 if float(deductible) == 0 else 1.00
        total *= Decimal(str(ded_factor))
        breakdown.append(QuoteBreakdownItem(label="免赔额调节系数", value=_format_money_label(deductible), factor=ded_factor))

    cov_amount = answers.get("coverage.coverage_amount")
    if cov_amount is not None:
        base_unit_by_cat = {
            "medical": 1000000.0,
            "critical_illness": 300000.0,
            "life": 500000.0,
            "accident": 300000.0,
        }
        base_unit = base_unit_by_cat.get(product.category, 500000.0)
        cov_ratio = max(0.5, float(cov_amount) / base_unit)
        # 医疗险百万保额边际递减，避免 300 万保额保费翻 3 倍失真
        if product.category == "medical" and cov_ratio > 1.0:
            cov_factor = round(1.0 + (cov_ratio - 1.0) * 0.25, 4)
        else:
            cov_factor = round(cov_ratio, 4)
        total *= Decimal(str(cov_factor))
        breakdown.append(QuoteBreakdownItem(label="保额调节系数", value=_format_money_label(cov_amount), factor=cov_factor))

    pay_period = answers.get("coverage.payment_period")
    if isinstance(pay_period, str) and pay_period.startswith('to_'):
        pay_period = f'{period_years(pay_period, age)}y'
    if pay_period in _DEFAULT_PAYMENT_PERIOD_FACTOR:
        pay_label, pay_factor = _DEFAULT_PAYMENT_PERIOD_FACTOR[pay_period]
        total *= Decimal(str(pay_factor))
        breakdown.append(QuoteBreakdownItem(label="缴费年限折算", value=pay_label, factor=pay_factor))

    cov_period = answers.get("coverage.coverage_period")
    if product.category == "critical_illness" and cov_period in _DEFAULT_COVERAGE_PERIOD_FACTOR:
        cp_label, cp_factor = _DEFAULT_COVERAGE_PERIOD_FACTOR[cov_period]
        if cp_factor != 1.0:
            total *= Decimal(str(cp_factor))
            breakdown.append(QuoteBreakdownItem(label="保障期限折算", value=cp_label, factor=cp_factor))

    final_premium = max(round_money(total), Decimal("1.00"))
    return QuoteCalculationOutcome(
        total_premium=final_premium,
        pricing_mode="demo_formula",
        breakdown=breakdown,
        mode_description="基于产品参考保费与险种因子公式估算（未匹配到专属费率表）",
        notes=[
            "当前产品暂未导入完整精算费率表，本报价为演示公式参考估算，有效期 24 小时。",
        ],
    )
