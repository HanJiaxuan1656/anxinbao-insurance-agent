from calendar import monthrange
from datetime import date, datetime
import hashlib
import json
import re
from typing import Any

from app.modules.order.exceptions import (
    InvalidOrderQuoteError,
    UnderwritingManualReviewError,
    UnderwritingRejectedError,
)
from app.modules.order.schemas import OrderCreate
from app.modules.pricing.exceptions import InvalidPricingParamsError
from app.modules.pricing.terms import BUSINESS_TZ, PERIOD_KEY, AgeLimits, period_years

_CN_ID_18_RE = re.compile(r"^\d{17}[\dXx]$")


def mask_id_no(raw: str) -> str:
    cleaned = raw.strip().upper()
    if len(cleaned) >= 12:
        return f"{cleaned[:6]}{'*' * (len(cleaned) - 10)}{cleaned[-4:]}"
    if len(cleaned) >= 6:
        return f"{cleaned[:2]}{'*' * (len(cleaned) - 4)}{cleaned[-2:]}"
    return "*" * len(cleaned)


def mask_phone(raw: str) -> str:
    cleaned = raw.strip()
    if len(cleaned) >= 7:
        return f"{cleaned[:3]}****{cleaned[-4:]}"
    return cleaned


def parse_birth_date_from_cn_id(
    id_no: str, *, today: date | None = None, party: str = "被保人",
) -> date | None:
    cleaned = id_no.strip()
    if not _CN_ID_18_RE.fullmatch(cleaned):
        return None
    year = int(cleaned[6:10])
    month = int(cleaned[10:12])
    day = int(cleaned[12:14])
    try:
        birth = date(year, month, day)
    except ValueError as exc:
        raise UnderwritingRejectedError(f"{party}身份证出生日期格式无效，请核对后重试") from exc

    ref = today or datetime.now(BUSINESS_TZ).date()
    if birth > ref:
        raise UnderwritingRejectedError(f"{party}身份证出生日期不能晚于当前日期")
    return birth


def calculate_age_on_date(birth: date, *, today: date | None = None) -> int:
    ref = today or datetime.now(BUSINESS_TZ).date()
    if birth > ref:
        raise UnderwritingRejectedError("被保人出生日期不能晚于当前日期")
    return ref.year - birth.year - ((ref.month, ref.day) < (birth.month, birth.day))


def parse_age_from_cn_id(id_no: str, *, today: date | None = None) -> int | None:
    birth = parse_birth_date_from_cn_id(id_no, today=today)
    if birth is None:
        return None
    return calculate_age_on_date(birth, today=today)


def evaluate_underwriting(
    data: OrderCreate,
    quote_answers: dict[str, Any],
    *,
    today: date | None = None,
    age_limits: AgeLimits | None = None,
    health_required: bool = True,
    guardian_required: bool = False,
) -> dict[str, Any]:
    """执行投保规则与核保校验，返回用于快照存储的脱敏结构化信息。"""
    if not data.disclosures_accepted:
        raise UnderwritingRejectedError("请先阅读并确认客户告知及保险条款")

    today = today or datetime.now(BUSINESS_TZ).date()
    same_id = data.holder.id_no == data.insured.id_no
    if data.insured.relation_to_holder == "self":
        if not same_id or data.holder.name != data.insured.name:
            raise UnderwritingRejectedError("本人投保时，投保人与被保人的姓名和证件号必须一致")
    elif same_id:
        raise UnderwritingRejectedError("为他人投保时，请分别填写投保人和被保人的证件号")

    holder_age = None
    if guardian_required:
        if data.insured.relation_to_holder != "child":
            raise UnderwritingRejectedError("本产品须由父母或法定监护人为未成年人投保")
        birth = parse_birth_date_from_cn_id(data.holder.id_no, today=today, party="投保人")
        if birth is None:
            raise UnderwritingManualReviewError("无法从证件核对监护人年龄，请转人工核保复议")
        holder_age = calculate_age_on_date(birth, today=today)
        if holder_age < 18:
            raise UnderwritingRejectedError("本产品要求投保监护人年满 18 周岁")

    if health_required and (data.health_disclosure.has_abnormal or data.health_disclosure.abnormal_items):
        items_text = "、".join(data.health_disclosure.abnormal_items)
        detail = f"（涉及：{items_text}）" if items_text else ""
        raise UnderwritingManualReviewError(
            f"健康告知存在异常{detail}，不支持在线直接标准承保，建议转人工核保复议。"
        )

    if health_required and data.health_disclosure.has_abnormal is None:
        raise UnderwritingRejectedError("请先明确回答健康告知问题")

    # 按证件或必填出生日期核算被保人年龄。
    quoted_age = quote_answers.get("insured.age")
    if type(quoted_age) is not int or not 0 <= quoted_age <= 105:
        raise InvalidOrderQuoteError("报价缺少有效的被保人年龄，请重新试算")
    id_birth = parse_birth_date_from_cn_id(data.insured.id_no, today=today)
    if id_birth is not None and data.insured.birth_date is not None and id_birth != data.insured.birth_date:
        raise UnderwritingRejectedError("被保人填写的出生日期与身份证出生日期不一致，请核对")
    effective_birth = id_birth or data.insured.birth_date
    if effective_birth is None:
        raise UnderwritingRejectedError("非 18 位居民身份证请填写被保人出生日期以核对投保年龄")
    actual_age = calculate_age_on_date(effective_birth, today=today)
    if actual_age != quoted_age:
        raise UnderwritingRejectedError(
            f"被保人实际周岁（{actual_age} 周岁）与试算年龄（{quoted_age} 周岁）不一致，请返回第 1 步重新试算保费"
        )
    if age_limits and (
        not age_limits.minimum <= actual_age <= age_limits.maximum
        or not age_limits.old_enough(effective_birth, today)
    ):
        raise UnderwritingRejectedError("被保人出生日期不符合产品投保年龄范围，请核对投保条件")

    id_gender = ("male" if int(data.insured.id_no[16]) % 2 else "female") if id_birth else None
    if id_gender and data.insured.gender is not None and data.insured.gender != id_gender:
        raise UnderwritingRejectedError("被保人填写的性别与身份证性别不一致，请核对")
    gender = id_gender or data.insured.gender
    quoted_gender = quote_answers.get("insured.gender")
    if quoted_gender is not None:
        if quoted_gender not in ("male", "female"):
            raise InvalidOrderQuoteError("报价缺少有效的被保人性别，请重新试算")
        if gender is None:
            raise UnderwritingRejectedError("非 18 位居民身份证请填写被保人性别以核对报价")
        if gender != quoted_gender:
            raise UnderwritingRejectedError("被保人性别与试算性别不一致，请返回第 1 步重新试算保费")

    holder_id_masked = mask_id_no(data.holder.id_no)
    insured_id_masked = mask_id_no(data.insured.id_no)
    holder_phone_masked = mask_phone(data.holder.phone)
    insured_phone_masked = mask_phone(data.insured.phone)

    beneficiary_snapshot: dict[str, Any] = {
        "type": data.beneficiary.type,
        "label": "法定受益人" if data.beneficiary.type == "legal" else "指定受益人",
    }
    if data.beneficiary.type == "designated":
        beneficiary_snapshot.update(
            {
                "name": data.beneficiary.name,
                "relation": data.beneficiary.relation,
                "ratio": data.beneficiary.ratio,
            }
        )

    return {
        "holder": {
            "name": data.holder.name,
            "id_no_masked": holder_id_masked,
            "phone": holder_phone_masked,
            **({"id_age": holder_age} if guardian_required else {}),
        },
        "insured": {
            "relation_to_holder": data.insured.relation_to_holder,
            "name": data.insured.name,
            "id_no_masked": insured_id_masked,
            "phone": insured_phone_masked,
            "id_age": actual_age,
            **({"gender": gender, "gender_source": "cn_id" if id_gender else "declared"} if gender else {}),
        },
        "beneficiary": beneficiary_snapshot,
    }


def compute_policy_expiry(
    effective_at: datetime,
    quote_answers: dict[str, Any],
) -> datetime | None:
    try:
        years = period_years(quote_answers.get(PERIOD_KEY), quote_answers.get("insured.age"))
    except InvalidPricingParamsError as exc:
        raise InvalidOrderQuoteError("无法核对保障期限，请取消订单后重新试算") from exc
    if years is None:
        return None
    # 按北京时间计算保单周年日，2 月 29 日在平年取 2 月末，返回原时区。
    start = effective_at.astimezone(BUSINESS_TZ) if effective_at.tzinfo else effective_at
    year = start.year + years
    expiry = start.replace(year=year, day=min(start.day, monthrange(year, start.month)[1]))
    return expiry.astimezone(effective_at.tzinfo) if effective_at.tzinfo else expiry


def build_order_fingerprint(user_id: int, data: OrderCreate) -> str:
    # 用规范化后的全部投保信息比对重试，原文仅用于本次计算，不写入订单快照。
    application = data.model_dump(mode="json", exclude={"client_request_id"})
    # 新增可选声明不改变未填写该字段的旧请求指纹。
    if application["insured"]["gender"] is None:
        application["insured"].pop("gender")
    payload = {
        "user_id": user_id,
        **application,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
