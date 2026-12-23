from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired, TypedDict
from uuid import UUID

from langchain.agents.middleware import AgentState
from langgraph.graph import MessagesState
from pydantic import BaseModel, Field

from app.core.config import settings


@dataclass(frozen=True)
class InsuranceAgentContext:
    """保险顾问Agent运行时上下文"""

    user_id: int
    thread_id: UUID | None = None


# 路由意图常量
Intent = Literal[
    "chitchat",
    "recommendation_plan",
    "claim",
    "human_handoff",
    "fallback",
]


class RouteResult(BaseModel):
    """意图识别结果"""

    intent: Intent = Field(description="本轮消息应该进入的工作流")
    reason: str = Field(description="判断该意图的理由")


# 单条 AI 消息的引用来源：{"ref-001": {"content": ..., ...}, ...}
AdditionalInfo = dict[str, Any]


DraftKind = Literal["plan", "plan_change", "claim", "handoff"]


class PendingDraft(TypedDict, total=False):
    """父图统一挂起草稿槽位，替代各业务分散的 pending_* 冗余字段。"""

    kind: DraftKind
    payload: dict[str, Any]
    draft_id: str | None


RetryKind = Literal["plan_rework", "plan_unissued", "claim", "handoff"]


class RetryState(TypedDict, total=False):
    """父图统一内部重试状态，纠偏提示不再污染持久化对话 messages。"""

    kind: RetryKind
    count: int
    hint: str | None
    failed_reply: str | None
    reply_prefix: str | None


def merge_additional_info(
    left: dict[str, AdditionalInfo] | None,
    right: dict[str, AdditionalInfo] | None,
) -> dict[str, AdditionalInfo]:
    """按 AI 消息 id 合并引用信息，并在超出上限时按插入顺序淘汰最旧条目。"""
    merged = dict(left or {})
    merged.update(right or {})
    max_entries = settings.llm.max_additional_info_entries
    if max_entries > 0 and len(merged) > max_entries:
        overflow = len(merged) - max_entries
        for stale_key in list(merged.keys())[:overflow]:
            merged.pop(stale_key, None)
    return merged


class InsuranceAgentState(MessagesState):
    """保险顾问主 Graph 精简状态。"""

    previous_workflow: Intent
    active_workflow: Intent
    chitchat_count: NotRequired[int]
    personal_profile_checked: NotRequired[bool]
    additional_info: NotRequired[
        Annotated[dict[str, AdditionalInfo], merge_additional_info]
    ]
    pending_draft: NotRequired[PendingDraft | None]
    retry_state: NotRequired[RetryState | None]


class WorkflowAgentState(AgentState):
    """工具型智能体子图共享状态契约：画像标记、草稿、重试与消息引用映射。"""

    personal_profile_checked: NotRequired[bool]
    pending_draft: NotRequired[PendingDraft | None]
    retry_state: NotRequired[RetryState | None]
    retry_anchor: NotRequired[int | None]
    additional_info: NotRequired[
        Annotated[dict[str, AdditionalInfo], merge_additional_info]
    ]
