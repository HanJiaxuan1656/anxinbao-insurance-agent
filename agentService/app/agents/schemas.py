from dataclasses import dataclass
from typing import Annotated, Any, Literal, NotRequired
from uuid import UUID

from langgraph.graph import MessagesState
from pydantic import BaseModel, Field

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


def merge_additional_info(
    left: dict[str, AdditionalInfo] | None,
    right: dict[str, AdditionalInfo] | None,
) -> dict[str, AdditionalInfo]:
    """按 AI 消息 id 合并引用信息，保留此前消息的引用。"""
    merged = dict(left or {})
    merged.update(right or {})
    return merged


class InsuranceAgentState(MessagesState):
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
    # 方案草稿：推荐子图生成、校验节点核对后由父图确认节点消费。
    # 中断从工具内移到父图节点后，避免 resume 重跑整个 ReAct 循环。
    pending_plan: NotRequired[dict[str, Any] | None]
    # 与当前待确认草稿绑定的唯一标识，用于校验决策归属，防止跨会话或重复提交。
    pending_draft_id: NotRequired[str | None]
    # 当前用户 id 属于调用级元数据，由 Runtime Context 提供，不进 State。
    # 拒绝方案后的重做计数：None 表示普通轮次；整数表示已重试次数。
    # 仅用于兜底"模型只说要重做却不调用工具"的情况，由 route 节点清零。
    retry_after_reject: NotRequired[int | None]
    # 普通推荐轮次里模型声称已出方案草稿/卡片却未调用 save_insurance_plan 时的补调计数。
    retry_unissued_plan_count: NotRequired[int | None]
    # 转人工工单草稿：由转人工子图收集、父图校验签发 draft_id 后交由确认节点消费。
    pending_handoff: NotRequired[dict[str, Any] | None]
    pending_handoff_draft_id: NotRequired[str | None]
    retry_handoff_count: NotRequired[int | None]
    # 理赔申请草稿：由理赔子图收集、父图校验保单并签发 draft_id 后交由确认节点消费。
    pending_claim: NotRequired[dict[str, Any] | None]
    pending_claim_draft_id: NotRequired[str | None]
    retry_claim_count: NotRequired[int | None]