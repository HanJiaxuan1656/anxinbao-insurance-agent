"""生成类模型的统一入口。

本项目的模型分两类：
1. 生成类（本模块负责）：意图识别 / 保险顾问 / 闲聊 / 智能理赔 / 转人工受理 / 条款整理，
   可在 205 本机 Ollama 与阿里百炼之间自由切换：全局改 CHAT_PROVIDER，
   单个节点改 ROUTE_PROVIDER / ADVISOR_PROVIDER / CHITCHAT_PROVIDER /
   CLAIM_PROVIDER / HANDOFF_PROVIDER / CLAUSE_PROVIDER（留空则跟随全局）。
2. 检索类（不在本模块）：Embedding、Rerank，固定走百炼，
   见 app/rag/vector_store.py、app/rag/retriever.py。
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any

from langchain.chat_models import init_chat_model
from langchain_core.messages import AIMessage

from app.core.config import settings


def build_chat_model(
    provider: str | None = None,
    *,
    max_tokens: int | None = None,
):
    """构造生成类模型，通道由 provider 或全局 CHAT_PROVIDER 决定。

    provider 为 None 或空字符串时回退到全局 settings.llm.provider，供五个节点
    分别指定自己的通道（Ollama / 百炼）；.env 里留空即解析为空字符串。
    传值时只影响本次构造。

    max_tokens 仅 RAG 条款整理会传：整篇 PDF 转 Markdown 需要大输出预算。
    其余节点不传，使用模型默认输出长度。
    """
    llm = settings.llm
    # .env 里留空写成 "KEY=" 会得到空字符串，与 None 同样视为跟随全局
    chosen = provider.strip() if provider and provider.strip() else llm.provider

    if chosen == "ollama":
        # 通道 A：原生 Ollama。
        # model_provider 必须显式给出：init_chat_model 靠模型名前缀推断
        # provider，"qwen3.8" 不匹配任何已知前缀，不指定会抛 ValueError。
        kwargs: dict[str, Any] = {
            "model": llm.ollama_model,
            "model_provider": "ollama",
            "base_url": llm.ollama_base_url,
            # 关闭思考，等价百炼侧的 extra_body={"thinking": ...}。
            # qwen3.8 是思考模型，不关会让 <think> 内容混进正文，
            # 破坏意图识别的结构化输出和条款 Markdown。
            "reasoning": llm.ollama_reasoning,
        }
        if max_tokens is not None:
            # ChatOllama 的参数叫 num_predict，不认识 max_tokens；
            # 且其 Pydantic 配了 extra="ignore"，传错不报错、只会静默失效。
            kwargs["num_predict"] = max_tokens

    elif chosen == "dashscope":
        # 通道 B：百炼 OpenAI 兼容端点。
        # 显式 model_provider="deepseek" 锁定原来的行为，不依赖名字推断。
        kwargs = {
            "model": llm.dashscope_chat_model,
            "model_provider": "deepseek",
            "api_key": settings.dashscope.api_key,
            "base_url": settings.dashscope.base_url,
            # 百炼专用：关闭思考。原生 Ollama 不认识该字段，故只在此分支传。
            "extra_body": {"thinking": {"type": "disabled"}},
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

    else:
        # 填错开关时立即暴露，避免静默走成别的分支
        raise ValueError(
            f"模型通道只支持 ollama / dashscope，当前为 {chosen!r}"
        )

    return init_chat_model(**kwargs)


def finish_reason_of(response: AIMessage) -> str | None:
    """
    "本次生成是否正常结束"的字段。
    百炼(OpenAI 兼容)在 response_metadata 里放 finish_reason；
    原生 Ollama 放 done_reason。两条通道取值统一后，
    pipeline.py 用 == "stop" 判断整篇条款是否完整才不会误判。
    """
    metadata = response.response_metadata or {}
    return metadata.get("finish_reason") or metadata.get("done_reason")


def register_client_cleanup(model: Any, resources: AsyncExitStack | None) -> None:
    """把模型底层 HTTP 客户端注册进资源栈，退出时一并关闭。

    ChatOpenAI 暴露 root_client / root_async_client；
    ChatOllama 暴露 _client / _async_client。
    两条通道字段名不同，按顺序探测，命中哪个关哪个；
    不注册会导致切换后客户端不释放、连接累积。
    """
    if resources is None:
        return

    sync_client = getattr(model, "root_client", None)
    if sync_client is None:
        sync_client = getattr(model, "_client", None)
    if sync_client is not None:
        resources.callback(sync_client.close)

    async_client = getattr(model, "root_async_client", None)
    if async_client is None:
        async_client = getattr(model, "_async_client", None)
    if async_client is not None:
        resources.push_async_callback(async_client.close)
