import re
from contextlib import AsyncExitStack
from typing import Literal

from langchain.messages import HumanMessage, SystemMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from app.core.llm import build_chat_model, register_client_cleanup
from app.agents.schemas import RouteResult
from app.agents.context_window import (
    ContextBudgetConfigurationError, ContextBudgetExceededError, estimate_context_tokens,
)
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


SYSTEM_PROMPT = """
你是保险商城智能客服的意图识别节点，请判断用户消息应该交给哪个工作流。

intent只能从以下选项中选择：
- recommendation_plan：保险产品咨询、产品条款、保险推荐、方案管理和投保咨询
- claim：报案、理赔责任、理赔材料、理赔流程和理赔进度
- human_handoff：投诉、高风险问题或用户明确要求人工服务
- chitchat：与保险业务无关的普通聊天
- fallback：无法判断用户意图
""".strip()

ROUTE_TOOLS = [convert_to_openai_tool(RouteResult)]


def _bounded_route_messages(message: str, context: str) -> list:
    system = SystemMessage(content=SYSTEM_PROMPT)
    llm = settings.llm

    def build(history):
        return [HumanMessage(f"历史对话信息：{history}\n用户本轮消息：{message}\n")]

    def count(messages):
        return estimate_context_tokens(
            messages, system_message=system, tools=ROUTE_TOOLS,
            chars_per_token=llm.context_chars_per_token,
        )

    if count([]) > llm.route_context_tokens:
        raise ContextBudgetConfigurationError
    minimal = build("")
    if count(minimal) > llm.route_context_tokens:
        raise ContextBudgetExceededError
    complete = build(context)
    if count(complete) <= llm.route_context_tokens:
        return [system, *complete]
    marker = "（历史上下文已截短）"
    if count(build(marker)) > llm.route_context_tokens:
        return [system, *minimal]
    low, high = 0, len(context)
    while low < high:
        middle = (low + high + 1) // 2
        if count(build(context[:middle] + marker)) <= llm.route_context_tokens:
            low = middle
        else:
            high = middle - 1
    return [system, *build(context[:low] + marker)]


def validate_user_message(message: str) -> None:
    """Reject impossible user inputs before they enter checkpoint history."""
    _bounded_route_messages(message, "")

class IntentRouter:

    def __init__(self, *, resources: AsyncExitStack | None = None) -> None:
        model = build_chat_model(settings.llm.route_provider)
        register_client_cleanup(model, resources)
        # 带有结构化输出的模型
        self.model = model.with_structured_output(RouteResult)

    async def route(
        self,
        message: str,
        context: str
    ) -> RouteResult | str:
        # 1.简单寒暄优先使用规则处理
        social_intent = match_social_intent(message)
        if social_intent:
            return response_by_social_intent(social_intent) #注意返回的是字符串

        # Budget errors must propagate rather than being disguised as fallback.
        model_messages = _bounded_route_messages(message, context)
        # 2.非寒暄消息，交给模型识别
        try:
            result = await self.model.ainvoke(model_messages)
            logger.info("模型意图识别完成", route_result=result)
            return result #已经设置模型结构化输出，返回的是RouteResult
        except Exception:
            logger.exception("模型意图识别失败")
            return RouteResult(
                intent="fallback",
                reason="模型意图识别失败",
            )

# 基于规则的识别是否为寒暄

# 寒暄类型枚举
SocialIntent = Literal["greeting", "thanks", "goodbye"]
# 寒暄的匹配规则
SOCIAL_PATTERNS = {
    "greeting": (
        r"(你|您)?好(呀|啊|哦)?",
        r"嗨",
        r"哈喽",
        r"hello",
        r"hi",
        r"在吗",
    ),
    "thanks": (
        r"谢谢(你|您)?",
        r"多谢(你|您)?",
        r"感谢(你|您)?",
        r"辛苦了",
    ),
    "goodbye": (
        r"再见",
        r"拜拜",
        r"先这样",
        r"没事了",
    ),
}
# 寒暄的固定回复
SOCIAL_RESPONSES = {
    "greeting": "您好，我是您的保险顾问，可以帮您咨询产品、推荐方案或办理理赔。",
    "thanks": "不客气，后续有保险问题可以随时问我。",
    "goodbye": "好的，后续需要帮助时随时联系我。",
}

def normalize_message(message: str) -> str:
    """格式化消息，去掉无效字符"""

    return re.sub(r"[\s，。！？、,.!?~～]", "", message).lower()


def match_social_intent(message: str) -> SocialIntent | None:
    """基于规则匹配的路由"""

    normalized = normalize_message(message)
    for intent, patterns in SOCIAL_PATTERNS.items():
        if any(re.fullmatch(pattern, normalized) for pattern in patterns):
            return intent
    return None

def response_by_social_intent(intent: SocialIntent):
    """根据规则识别出的意图返回固定回复"""

    return SOCIAL_RESPONSES.get(intent)


def init_intent_router(*, resources: AsyncExitStack | None = None) -> IntentRouter:
    """构造意图路由器，并将模型底层客户端注册到生命周期资源栈。"""
    return IntentRouter(resources=resources)
