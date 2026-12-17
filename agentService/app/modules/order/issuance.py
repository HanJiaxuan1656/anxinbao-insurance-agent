"""核对原报价与投保快照。仅用于待支付订单，不影响已出单重放与取消。"""

from decimal import Decimal, InvalidOperation
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.modules.pricing.models import PremiumQuote
from app.modules.pricing.terms import PERIOD_KEY
from app.modules.product.models import Product

from .exceptions import InvalidOrderQuoteError


class _Party(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=40)
    id_no_masked: str = Field(pattern=r'^(?:[A-Z0-9]{2}\*{2,7}[A-Z0-9]{2}|[A-Z0-9]{6}\*{2,14}[A-Z0-9]{4})$')
    phone: str = Field(pattern=r'^1[3-9]\d\*{4}\d{4}$')


class _Holder(_Party):
    id_age: int | None = Field(default=None, ge=0)


class _Insured(_Party):
    relation_to_holder: Literal['self', 'spouse', 'child', 'parent']
    id_age: int = Field(ge=0, le=105)
    gender: Literal['male', 'female'] | None = None
    gender_source: Literal['cn_id', 'declared'] | None = None


class _LegalBeneficiary(BaseModel):
    type: Literal['legal']


class _DesignatedBeneficiary(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)

    type: Literal['designated']
    name: str = Field(min_length=1, max_length=40)
    relation: str = Field(min_length=1, max_length=30)
    ratio: int = Field(ge=1, le=100)


class ApplicationSnapshot(BaseModel):
    model_config = ConfigDict(strict=True)

    holder: _Holder
    insured: _Insured
    beneficiary: _LegalBeneficiary | _DesignatedBeneficiary = Field(discriminator='type')
    disclosures_accepted: bool
    health_abnormal: bool | None = None
    quote_answers: dict[str, Any]


def _amount(value: object) -> Decimal:
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise InvalidOrderQuoteError('订单或报价金额无效，请重新试算') from exc
    if not amount.is_finite() or not 0 < amount <= Decimal('999999999999.99'):
        raise InvalidOrderQuoteError('订单或报价金额无效，请重新试算')
    return amount


def original_answers(quote: PremiumQuote, product: Product) -> dict[str, Any]:
    """旧报价可能只在 request_params 中留存参数，存在两份时必须一致。"""
    params = quote.request_params
    if not isinstance(params, dict) or not isinstance(params.get('scenario', ''), str):
        raise InvalidOrderQuoteError('原报价请求参数异常，请重新试算')
    saved = params.get('answers')
    answers = quote.answers if quote.answers is not None else saved
    if not isinstance(answers, dict) or (saved is not None and answers != saved):
        raise InvalidOrderQuoteError('原报价参数缺失或不一致，请重新试算')
    age, plan_code = answers.get('insured.age'), answers.get('plan_code')
    if type(age) is not int or not 0 <= age <= 105 or not isinstance(plan_code, str) or not plan_code.strip():
        raise InvalidOrderQuoteError('报价缺少有效的年龄或保障计划，请重新试算')
    _amount(answers.get('coverage.coverage_amount'))
    # 旧版医疗、意外模板没有期限字段，单张保单均为一年。寿险和重疾险不能这样补。
    legacy_annual = (
        quote.schema_version == 'category_default.v1' and product.category in ('medical', 'accident')
    ) or (
        quote.schema_version == '2026-06-09.v1'
        and (product.id, product.category) in {(6, 'medical'), (10, 'accident')}
    )
    if PERIOD_KEY not in answers and legacy_annual:
        return {**answers, PERIOD_KEY: '1y'}
    if not isinstance(answers.get(PERIOD_KEY), str) or not answers[PERIOD_KEY].strip():
        raise InvalidOrderQuoteError('原报价缺少保障期限，请重新试算')
    return dict(answers)


def verify_application(
    snapshot: dict[str, Any], item: dict[str, Any], quote: PremiumQuote, answers: dict[str, Any],
) -> ApplicationSnapshot:
    try:
        application = ApplicationSnapshot.model_validate(snapshot)
    except ValidationError as exc:
        raise InvalidOrderQuoteError('投保资料缺失或格式异常，请取消订单后重新投保') from exc
    if not application.disclosures_accepted:
        raise InvalidOrderQuoteError('订单缺少客户告知确认，请取消订单后重新投保')

    if application.insured.relation_to_holder == "self" and (
        application.holder.name != application.insured.name
        or application.holder.id_no_masked != application.insured.id_no_masked
    ):
        raise InvalidOrderQuoteError("本人投保的身份资料不一致，请取消后重新投保")

    quoted_gender = answers.get('insured.gender')
    insured = application.insured
    if quoted_gender is not None:
        if insured.gender != quoted_gender or insured.gender_source is None:
            raise InvalidOrderQuoteError("该订单缺少一致的被保人性别核验，请取消后重新投保")
        if insured.gender_source == 'cn_id':
            masked = insured.id_no_masked
            if not re.fullmatch(r'\d{6}\*{8}\d{3}[\dX]', masked):
                raise InvalidOrderQuoteError("该订单的被保人证件性别无法核对，请取消后重新投保")
            id_gender = 'male' if int(masked[16]) % 2 else 'female'
            if id_gender != insured.gender:
                raise InvalidOrderQuoteError("该订单的被保人性别与证件不一致，请取消后重新投保")

    # 老报价在升级前建单时保存原值，升级后建单时则明确记录已核对的一年期。
    # 两者只允许这一处差异，且订单明细和建单快照中的期间必须相同。
    original = quote.answers if quote.answers is not None else quote.request_params['answers']
    if (
        application.quote_answers not in (original, answers)
        or type(application.quote_answers.get('insured.age')) is not int
        or application.insured.id_age != answers['insured.age']
        or item.get('plan_code') != answers['plan_code']
        or item.get('payment_period') != answers.get('coverage.payment_period')
        or item.get('coverage_period') != application.quote_answers.get(PERIOD_KEY)
        or _amount(item.get('coverage_amount')) != _amount(answers['coverage.coverage_amount'])
        or _amount(item.get('premium_amount')) != quote.total_premium
    ):
        raise InvalidOrderQuoteError('投保信息或保障参数与原报价不一致，请取消订单后重新试算')
    return application
