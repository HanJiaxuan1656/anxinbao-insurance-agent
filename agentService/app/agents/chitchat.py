from typing import NotRequired

from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage, AIMessageChunk, SystemMessage
from langgraph.graph import StateGraph

from app.agents.schemas import InsuranceAgentState
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

SYSTEM_MESSAGE = """
你是保险智能客服，负责处理与保险业务无关的普通聊天。

要求：
1. 回复友好、自然，最多两句话。
2. 不假装有个人经历、情感、实时信息或外部能力。
3. 不回答医疗、法律、投资等高风险专业建议。
4. 每次回复都自然引导用户回到保险产品、投保或理赔业务。
5. 超出能力范围时，如实说明无法提供。
""".strip()



class ChitchatState(InsuranceAgentState):
    """闲聊子Agent状态"""

    chitchat_count: NotRequired[int]


class ChitchatAgent:

    def __init__(self) -> None:
        self.model = init_chat_model(
            model=settings.llm.chat_model,
            api_key=settings.llm.api_key,
            base_url=settings.llm.base_url,
            extra_body={"thinking": {"type": "disabled"}},
        )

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

        # 用 astream 而非 ainvoke：astream_events(v2) 只会在模型流式调用时
        # 产出 on_chat_model_stream，前端才能逐字收到 message 事件。
        merged: AIMessageChunk | None = None
        async for chunk in self.model.astream(
            [SystemMessage(content=SYSTEM_MESSAGE), *state["messages"]]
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


def init_chitchat_agent():
    return ChitchatAgent().build()