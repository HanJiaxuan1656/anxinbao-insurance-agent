"""把出单时已核对的试算资料与推荐时的画像分开，兼容旧保单的只读展示。"""

import re
from typing import Any
from uuid import UUID

_PROFILE_KEYS = ("age", "gender", "social_security", "occupation_class")
_INSURED_PROFILE_KEYS = (
    "insured_name",
    "name",
    "holder_name",
    "insured_for",
    "relation",
    "relationship",
    "关系",
    "被保人",
    "被保险人",
    "投保对象",
    "对象",
)
_ACTION_HINT_SUFFIX_RE = re.compile(
    r"[（(][^）)]*(?:确认|待确认|投保)[^）)]*[）)]$"
)


def issued_profile(answers: dict[str, Any]) -> dict[str, Any]:
    return {
        key: answers[f"insured.{key}"]
        for key in _PROFILE_KEYS
        if answers.get(f"insured.{key}") is not None
    }


def readable_snapshot(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if not snapshot or not isinstance(snapshot.get("quote_answers"), dict):
        return snapshot
    profile = issued_profile(snapshot["quote_answers"])
    if not profile:
        return snapshot
    result = {**snapshot, "insured_profile": profile}
    original = snapshot.get("insured_profile")
    if isinstance(original, dict) and original and original != profile:
        result.setdefault("recommendation_profile", original)
    return result


def _clean_profile_name(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = _ACTION_HINT_SUFFIX_RE.sub("", raw.strip()).strip()
    return cleaned[:80] if cleaned else None


def _extract_profile_name(profile: Any) -> str | None:
    if not isinstance(profile, dict) or not profile:
        return None
    for key in _INSURED_PROFILE_KEYS:
        value = _clean_profile_name(profile.get(key))
        if value:
            return value
    return "本人"


def _extract_holder_name(profile: Any) -> str | None:
    if not isinstance(profile, dict):
        return None
    return _clean_profile_name(profile.get("holder_name"))


def apply_legacy_profiles(
    policies: list[Any],
    insured_item_profiles: list[tuple[UUID, int, Any]],
) -> None:
    """仅为缺失画像的历史保单补充展示信息，不修改数据库或生成交易记录。"""
    missing = {
        policy.application_no: policy
        for policy in policies
        if policy.application_no
        and policy.application_no.startswith("APP-")
        and not policy.application_no.startswith("APP-ORD-")
        and not (policy.policy_snapshot or {}).get("insured_profile")
    }
    if not missing:
        return
    for item_id, product_id, profile in insured_item_profiles:
        policy = missing.get(f"APP-{item_id.hex[:16].upper()}")
        if (
            not policy
            or policy.product_id != product_id
            or not isinstance(profile, dict)
            or not profile
        ):
            continue
        policy.insured_name = policy.insured_name or _extract_profile_name(profile)
        policy.holder_name = policy.holder_name or _extract_holder_name(profile)
        policy.policy_snapshot = {
            **(policy.policy_snapshot or {}),
            "insured_profile": profile,
        }
