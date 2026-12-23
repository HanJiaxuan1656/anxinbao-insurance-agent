import re
from contextlib import AsyncExitStack
from typing import Literal

from langchain.messages import HumanMessage, SystemMessage
from app.core.llm import build_chat_model, register_client_cleanup
from app.agents.schemas import RouteResult
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


SYSTEM_PROMPT = """
你是保险商城智能客服的意图识别节点，请判断用户消息应该交给哪个工作流。

intent只能从以下选项中选择：
- recommendation_plan：保险产品咨询、产品条款、保险推荐、方案管理和投保咨询；用户未提及本人保单或已发生出险，仅针对某款产品名询问“能不能赔/赔付条件/核定时效/条款责任”等售前规则咨询也优先选择本项
- claim：本人保单报案、已出险理赔申请、理赔进度查询，以及围绕已购保单的理赔责任、理赔材料与理赔流程咨询
- human_handoff：投诉、纠纷、核保人工复议、理赔争议、高风险问题或用户明确要求人工服务
- chitchat：与保险业务无关的普通聊天
- fallback：无法判断用户意图

多轮延续规则：
- 当“上轮对话工作流”为 human_handoff，且“上轮对话AI回复”正在向用户询问或核对转人工所需信息（如姓名、联系电话、遇到的问题、保单号、方便回电时间或补充修改意见）时，只要用户本轮是在提供、补充或修正这些信息（即使回答很简短，或内容涉及保险产品、保单号、理赔情况），必须继续选择 human_handoff；
- 当“上轮对话工作流”为 claim，且“上轮对话AI回复”正在向用户确认理赔保单、询问出险情况、理赔金额或补充理赔说明时，只要用户本轮是在选择保单、补充出险信息、填写金额或确认理赔（哪怕回答很简短或仅是一串数字/保单号），必须继续选择 claim；
- 只有当用户明确表示取消当前流程、要求“转人工”，或明显转向无关的新业务咨询时，才切换到其他工作流。
""".strip()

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

        # 2.非寒暄消息，交给模型识别
        try:
            result = await self.model.ainvoke(
                [
                    SystemMessage(content=SYSTEM_PROMPT),
                    HumanMessage(f"历史对话信息：{context}\n用户本轮消息：{message}\n"),
                ]
            )
            logger.info("模型意图识别完成", intent=result.intent)
            return result #已经设置模型结构化输出，返回的是RouteResult
        except Exception as exc:
            from app.core.capabilities import capabilities
            capabilities.pause_chat()
            logger.warning("模型意图识别失败", kind=type(exc).__name__)
            return "智能顾问暂不可用，请稍后重试。您仍可在个人中心查询保单和申请理赔。"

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