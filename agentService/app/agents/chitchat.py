from contextlib import AsyncExitStack
from typing import Annotated, NotRequired, TypedDict

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    SystemMessage,
)
from langgraph.graph import StateGraph, add_messages
from app.agents.workflows.common import build_dialogue_context
from app.core.llm import build_chat_model, register_client_cleanup
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

SYSTEM_MESSAGE = """
你是保险智能客服，负责处理与保险业务无关的普通聊天。

要求：
1. 全程使用简体中文，回复友好、自然，最多两句话。
2. 不假装有个人经历、情感、实时信息或外部能力。
3. 不回答医疗、法律、投资等高风险专业建议。
4. 每次回复都自然引导用户回到保险产品、投保或理赔业务。
5. 超出能力范围时，如实说明无法提供。
""".strip()



class ChitchatState(TypedDict):
    """闲聊子Agent窄状态：仅声明闲聊分支所需字段。"""

    messages: Annotated[list[AnyMessage], add_messages]
    previous_workflow: NotRequired[str]
    chitchat_count: NotRequired[int]


class ChitchatAgent:

    def __init__(self, *, resources: AsyncExitStack | None = None) -> None:
        self.model = build_chat_model(settings.llm.chitchat_provider)
        register_client_cleanup(self.model, resources)

    async def handle_chitchat(
        self,
        state: ChitchatState,
    ) -> dict:
        count = state.get("chitchat_count", 0)

        # 上一轮不是闲聊，重新开始计数
        if state.get("previous_workflow") != "chitchat":
            count = 0

        logger.info("处理闲聊消息", chitchat_count=count)

        if count >= settings.llm.max_chitchat_count:
            return {
                "messages": [
                    AIMessage("我主要协助处理保险产品、投保和理赔咨询，请告诉我想办理或了解的事项。")
                ]
            }

        from app.agents.evidence import SENSITIVE
        if SENSITIVE.search(state["messages"][-1].text):
            return {"messages": [AIMessage("请明确需要核实条款的产品名称，方便查询原文。")]}

        # 过滤工具调用链与空消息，避免未绑定 tools 的闲聊模型收到 tool_calls/ToolMessage 报错；
        # 用 astream 而非 ainvoke：astream 才能产出 chunk 供前端流式接收。
        dialogue_messages = build_dialogue_context(
            state["messages"], strip_refs=True
        )
        merged: AIMessageChunk | None = None
        async for chunk in self.model.astream(
            [SystemMessage(content=SYSTEM_MESSAGE), *dialogue_messages]
        ):
            merged = chunk if merged is None else merged + chunk
        # 合并后的 chunk 要还原成一条完整 AIMessage 再写入 state，
        # 否则历史接口 aget_state 读到的会是碎片/空消息，刷新也看不到。
        response = (
            AIMessage(content=merged.text)
            if merged is not None and merged.text
            else AIMessage("暂时无法回复，请稍后再试。")
        )
        return {
            "messages": [response],
            "chitchat_count": count + 1,
        }

    def build(self, *, checkpointer: bool | object = False):  # 闲聊子Agent
        builder = StateGraph(ChitchatState)
        builder.add_node("handle_chitchat", self.handle_chitchat)
        builder.set_entry_point("handle_chitchat") # start->handle_chitchat
        builder.set_finish_point("handle_chitchat") # handle_chitchat->end

        return builder.compile(checkpointer=checkpointer)


def init_chitchat_agent(
    *,
    resources: AsyncExitStack | None = None,
    checkpointer: bool | object = False,
):
    return ChitchatAgent(resources=resources).build(checkpointer=checkpointer)