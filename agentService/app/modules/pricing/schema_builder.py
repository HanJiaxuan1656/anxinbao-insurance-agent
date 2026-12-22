"""动态试算表单组装、承保规则裁剪与入参归一化校验。"""

from typing import Any

from app.modules.pricing.exceptions import InvalidPricingParamsError
from app.modules.pricing.models import ProductPricingSchema
from app.modules.pricing.schemas import (
    PricingField,
    PricingFieldOption,
    PricingSchemaRead,
)
from app.modules.pricing.terms import (
    PERIOD_KEY,
    ProductTerms,
    default_periods,
    occupation_options,
    period_years,
    product_age_limits,
)
from app.modules.product.models import Product


def _period_options(periods: tuple[str, ...]) -> list[dict[str, str]]:
    def label(value: str) -> str:
        if value == "lifetime":
            return "终身"
        if value.startswith("to_"):
            return f"至{value[3:]}周岁"
        return f"{value[:-1]}年"

    return [{"value": value, "label": label(value)} for value in periods]


def _coverage_field(product: Product, terms: ProductTerms | None = None) -> PricingField:
    periods = default_periods(product, terms)
    return PricingField(
        key=PERIOD_KEY,
        label="保障期限",
        type="select",
        options=_period_options(periods),
        default=periods[0] if len(periods) == 1 else None,
    )


def _pick_default_age(age_min: int, age_max: int) -> int:
    if age_max <= 17:
        return min(max(age_min, 5), age_max)
    if age_min >= 50:
        return min(max(age_min, 55), age_max)
    return min(max(age_min, 30), age_max)


def format_money_label(amount: int | float) -> str:
    value = int(amount)
    if value == 0:
        return "0 元"
    if value >= 10000 and value % 10000 == 0:
        return f"{value // 10000} 万元"
    return f"{value:,} 元"


def resolve_field_options(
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
            label = format_money_label(raw) if field.type == "money" else str(raw)
            resolved.append(PricingFieldOption(value=raw, label=label))
        else:
            resolved.append(PricingFieldOption(value=str(raw), label=str(raw)))
    return resolved


def parse_occupation_range(token: str) -> tuple[int, int] | None:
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
        options = resolve_field_options(field, plan_options)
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


def _apply_product_terms(
    product: Product,
    schema: PricingSchemaRead,
    terms: ProductTerms | None = None,
) -> PricingSchemaRead:
    """展示和校验共用同一组字段。专属模板只能进一步缩小条款规定的范围。"""
    resolved_terms = terms or ProductTerms()
    fields = {field.key: field for field in schema.fields}

    def restrict(key: str, options: list[Any], label: str, field_type: str = "select") -> None:
        field = fields.get(key)
        if field is None:
            field = PricingField(key=key, label=label, type=field_type)
            schema.fields.append(field)
            fields[key] = field
        elif schema.source == "configured" and field.options:
            allowed = resolve_field_options(field, schema.plan_options)
            if key == "insured.occupation_class":
                ranges = [parse_occupation_range(str(opt.value)) for opt in allowed]
                options = [
                    o
                    for o in options
                    if any(r and r[0] <= int(o["value"]) <= r[1] for r in ranges)
                ]
            else:
                values = {opt.value for opt in allowed}
                options = [
                    o
                    for o in options
                    if (o["value"] if isinstance(o, dict) else o) in values
                ]
        if not options:
            raise InvalidPricingParamsError(f"产品条款与模板的{label}不一致，请联系客服核对")
        field.options, field.required, field.label = options, True, label
        field.options_ref = None
        if field.default not in [o["value"] if isinstance(o, dict) else o for o in options]:
            field.default = None

    if resolved_terms.amounts:
        amount = fields.get("coverage.coverage_amount")
        label = resolved_terms.amount_label or (amount.label if amount else "基本保险金额")
        restrict("coverage.coverage_amount", list(resolved_terms.amounts), label, "money")
    if resolved_terms.deductible is not None:
        restrict("coverage.deductible", [resolved_terms.deductible], "免赔额", "money")
    if resolved_terms.payments:
        restrict("coverage.payment_period", _period_options(resolved_terms.payments), "缴费年限")
    if resolved_terms.periods:
        restrict(PERIOD_KEY, _period_options(resolved_terms.periods), "保障期限")
    classes = occupation_options(product, resolved_terms)
    if classes and all(c.isdigit() for c in classes):
        restrict(
            "insured.occupation_class",
            [{"value": c, "label": f"{c}类"} for c in classes],
            "承保职业",
        )
    if resolved_terms.match_payment:
        schema.rules.append({"type": "payment_matches_coverage"})
    schema.health_disclosure_required = resolved_terms.health_required
    schema.guardian_required = resolved_terms.guardian_required
    defaults = compute_default_answers(schema.fields, schema.plan_options)
    pay_key = "coverage.payment_period"
    if resolved_terms.match_payment:
        defaults[pay_key] = defaults[PERIOD_KEY]
    elif pay_key in defaults and defaults.get(PERIOD_KEY) != "lifetime":
        years = period_years(defaults.get(PERIOD_KEY), defaults.get("insured.age"))
        if years and defaults[pay_key] != "annual" and period_years(defaults[pay_key], defaults["insured.age"]) > years:
            choices = resolve_field_options(fields[pay_key], schema.plan_options)
            defaults[pay_key] = next(
                (o.value for o in choices if period_years(o.value, defaults["insured.age"]) <= years),
                None,
            )
    schema.default_answers = defaults
    return schema


def build_schema_read(
    product: Product,
    schema_orm: ProductPricingSchema | Any | None,
    *,
    scenario: str = "premium_by_coverage",
    terms: ProductTerms | None = None,
) -> PricingSchemaRead:
    if schema_orm is None and scenario != "premium_by_coverage":
        raise InvalidPricingParamsError("当前产品未配置该试算场景，请选择按保额试算")
    schema = _build_schema(product, schema_orm, scenario=scenario, terms=terms)
    return _apply_product_terms(product, schema, terms=terms)


def _build_schema(
    product: Product,
    schema_orm: ProductPricingSchema | Any | None,
    *,
    scenario: str = "premium_by_coverage",
    terms: ProductTerms | None = None,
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
        limits = product_age_limits(product, terms)
        for field in fields:
            if field.key == "insured.age":
                field.min = max(limits.minimum, field.min if field.min is not None else 0)
                field.max = min(limits.maximum, field.max if field.max is not None else 105)
                if field.min > field.max:
                    raise InvalidPricingParamsError("试算模板与产品投保年龄范围不符，请联系客服核对")
                if field.default is not None and not field.min <= field.default <= field.max:
                    field.default = None
        if not any(field.key == PERIOD_KEY for field in fields):
            fields.append(_coverage_field(product, terms))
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

    return _build_default_schema_for_product(product, scenario=scenario, terms=terms)


def _build_default_schema_for_product(
    product: Product,
    *,
    scenario: str,
    terms: ProductTerms | None = None,
) -> PricingSchemaRead:
    limits = product_age_limits(product, terms)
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
        occ_options = [{"value": c, "label": f"{c}类"} for c in occupation_options(product, terms)]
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

    fields.append(_coverage_field(product, terms))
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

        options = resolve_field_options(field, schema.plan_options)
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
    age = normalized.get("insured.age")
    years = period_years(normalized.get(PERIOD_KEY), age)
    payment = normalized.get("coverage.payment_period")
    if years is not None and payment and payment != "annual":
        pay_years = period_years(payment, age)
        if any(rule.get("type") == "payment_matches_coverage" for rule in schema.rules):
            if pay_years != years:
                raise InvalidPricingParamsError("该产品缴费期间必须与保障期间一致")
        elif pay_years is None or pay_years > years:
            raise InvalidPricingParamsError("缴费年限不能超过保障期间")
    return normalized
