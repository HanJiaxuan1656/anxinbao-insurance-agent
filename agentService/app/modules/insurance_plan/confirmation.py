"""Identity checks shared by the HTTP boundary and confirmation node."""

import re
from typing import Any

from app.core.exceptions import ApplicationError


_DRAFT_ID = re.compile(r"[0-9a-f]{32}\Z")


class StalePlanDecisionError(ApplicationError):
    status_code = 409
    code = "STALE_PLAN_DECISION"
    message = "方案已更新或确认已失效，请刷新后查看当前方案；旧版草稿请重新生成。"


def require_matching_draft(
    pending_plan: Any, decision: Any,
) -> str:
    """Reject stale/legacy decisions before changing state or writing data."""
    if not isinstance(pending_plan, dict) or not isinstance(decision, dict):
        raise StalePlanDecisionError
    draft_id = pending_plan.get("_draft_id")
    if (
        not isinstance(draft_id, str)
        or _DRAFT_ID.fullmatch(draft_id) is None
        or decision.get("draft_id") != draft_id
        or decision.get("action") not in ("approve", "reject", "discard")
    ):
        raise StalePlanDecisionError
    return draft_id
