"""Server-owned handoff draft identity validation at both resume boundaries."""

import re
from typing import Any

from app.core.exceptions import ApplicationError


HANDOFF_CONFIRMATION_TYPE = "human_handoff_confirmation"
_DRAFT_ID = re.compile(r"[0-9a-f]{32}\Z")


class StaleHandoffDecisionError(ApplicationError):
    status_code = 409
    code = "STALE_HANDOFF_DECISION"
    message = "人工服务草稿已更新或确认已失效，请刷新后查看当前草稿；旧版草稿请重新生成。"


def require_matching_handoff_draft(pending_handoff: Any, decision: Any) -> str:
    """Reject stale, untyped or cross-workflow decisions before side effects."""
    if not isinstance(pending_handoff, dict) or not isinstance(decision, dict):
        raise StaleHandoffDecisionError
    draft_id = pending_handoff.get("_draft_id")
    if (
        not isinstance(draft_id, str)
        or _DRAFT_ID.fullmatch(draft_id) is None
        or decision.get("type") != HANDOFF_CONFIRMATION_TYPE
        or decision.get("draft_id") != draft_id
        or decision.get("action") not in ("approve", "reject", "discard")
    ):
        raise StaleHandoffDecisionError
    return draft_id
