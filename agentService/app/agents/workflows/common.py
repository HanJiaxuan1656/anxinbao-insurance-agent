"""各工作流共用的内部消息和服务端标识处理。"""

from uuid import UUID

from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from app.agents.schemas import InsuranceAgentContext


def internal_instruction_message(content: str) -> HumanMessage:
    """构造仅用于驱动模型重做的内部提示，不在历史接口和闲聊中展示给用户。"""
    return HumanMessage(
        content=content,
        additional_kwargs={"internal_instruction": True},
    )


def parse_draft_uuid(draft_id: str | None) -> UUID | None:
    """只解析检查点中的草稿标识，重放确认时不能生成新标识。"""
    try:
        return UUID(str(draft_id))
    except (TypeError, ValueError):
        return None


def resolve_thread_uuid(
    runtime: Runtime[InsuranceAgentContext],
    config: RunnableConfig | None,
) -> UUID | None:
    context_thread_id = getattr(runtime.context, "thread_id", None)
    if isinstance(context_thread_id, UUID):
        return context_thread_id
    if isinstance(context_thread_id, str) and context_thread_id.strip():
        try:
            return UUID(context_thread_id.strip())
        except ValueError:
            return None
    configurable = (config or {}).get("configurable", {})
    raw_thread_id = configurable.get("thread_id")
    if isinstance(raw_thread_id, UUID):
        return raw_thread_id
    if isinstance(raw_thread_id, str) and raw_thread_id.strip():
        try:
            return UUID(raw_thread_id.strip())
        except ValueError:
            return None
    return None
