from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired

from langgraph.graph import MessagesState
from langchain.agents.middleware import AgentState
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.modules.human_ticket.schemas import HandoffTicketCreate
from app.agents.contracts import CollaborationState


class HandoffDraftRequest(BaseModel):
    """Model-visible collection fields; identity and status are server-owned."""

    model_config = ConfigDict(extra="forbid")
    category: str = Field(min_length=1, max_length=50)
    reason: str = Field(min_length=1, max_length=2000)
    contact_name: str | None = Field(default=None, max_length=100)
    contact_phone: str = Field(min_length=6, max_length=40)
    policy_no: str | None = Field(default=None, max_length=80)
    preferred_time: str | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def normalize_ticket_fields(self) -> "HandoffDraftRequest":
        validated = HandoffTicketCreate.model_validate(self.model_dump())
        for key, value in validated.model_dump().items():
            setattr(self, key, value)
        return self


class HandoffAgentState(AgentState):
    pending_handoff: NotRequired[dict[str, Any] | None]

@dataclass(frozen=True)
class InsuranceAgentContext:
    """保险顾问Agent运行时上下文"""

    user_id: int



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


def merge_additional_info(
    left: dict[str, AdditionalInfo] | None,
    right: dict[str, AdditionalInfo] | None,
) -> dict[str, AdditionalInfo]:
    """按 AI 消息 id 合并引用信息，保留此前消息的引用。"""
    merged = dict(left or {})
    merged.update(right or {})
    return merged


class InsuranceAgentState(MessagesState, CollaborationState):
    """保险顾问主Graph状态"""

    previous_workflow: Intent
    active_workflow: Intent
    # 子图 ChitchatState 会写入该字段；父图也声明，
    # 保证子图输出能正确合并回父图 state。
    chitchat_count: NotRequired[int]
    # 各 AI 消息的引用来源，key 为 AIMessage.id；
    # custom 事件不自动进 State，由 ChatService 流结束后写入。
    additional_info: NotRequired[Annotated[
        dict[str, AdditionalInfo], merge_additional_info
    ]]
    # 方案草稿：推荐子图生成、父图确认节点消费。
    # 中断从工具内移到父图节点后，避免 resume 重跑整个 ReAct 循环。
    pending_plan: NotRequired[dict[str, Any] | None]
    pending_handoff: NotRequired[dict[str, Any] | None]
    # 当前用户 id 属于调用级元数据，由 Runtime Context 提供，不进 State。
    # 拒绝方案后的重做计数：None 表示普通轮次；整数表示已重试次数。
    # 仅用于兜底"模型只说要重做却不调用工具"的情况，由 route 节点清零。
    retry_after_reject: NotRequired[int | None]
