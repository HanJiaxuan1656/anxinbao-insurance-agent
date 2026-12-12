from contextlib import AsyncExitStack
from typing import NotRequired

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
)
from langgraph.graph import StateGraph
from app.core.llm import build_chat_model, register_client_cleanup
from app.agents.schemas import InsuranceAgentState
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



class ChitchatState(InsuranceAgentState):
    """闲聊子Agent状态"""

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

        # 过滤工具调用链与空消息，避免未绑定 tools 的闲聊模型收到 tool_calls/ToolMessage 报错；
        # 用 astream 而非 ainvoke：astream 才能产出 chunk 供前端流式接收。
        dialogue_messages = _plain_dialogue_messages(state["messages"])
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

    def build(self):  #闲聊子Agent
        builder = StateGraph(ChitchatState)
        builder.add_node("handle_chitchat", self.handle_chitchat)
        builder.set_entry_point("handle_chitchat") # start->handle_chitchat
        builder.set_finish_point("handle_chitchat") # handle_chitchat->end

        # 使用父Graph提供的Checkpointer，保存子图私有状态
        return builder.compile(checkpointer=True)


def _plain_dialogue_messages(messages: list[BaseMessage]) -> list[BaseMessage]:
    """仅保留纯文本对话消息，过滤推荐分支残留的工具调用与内部纠偏指令。"""
    return [
        message
        for message in messages
        if (
            isinstance(message, HumanMessage)
            and not message.additional_kwargs.get("internal_instruction")
        )
        or (isinstance(message, AIMessage) and not message.tool_calls and message.text)
    ]


def init_chitchat_agent(*, resources: AsyncExitStack | None = None):
    return ChitchatAgent(resources=resources).build()