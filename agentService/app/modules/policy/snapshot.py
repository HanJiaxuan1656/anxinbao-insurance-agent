"""把出单时已核对的试算资料与推荐时的画像分开，兼容旧保单的只读展示。"""

from typing import Any


_PROFILE_KEYS = ("age", "gender", "social_security", "occupation_class")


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
