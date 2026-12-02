"""生成类模型的统一入口。

本项目的模型分两类：
1. 生成类（本模块负责）：意图识别 / 方案顾问 / 转人工收集 / 产品研究员 /
   方案复核员 / 闲聊 / 回答质量评测。每个使用点通过独立的
   *_PROVIDER 显式指定通道，没有全局开关：
   ROUTE_PROVIDER、ADVISOR_PROVIDER、HANDOFF_PROVIDER、
   RESEARCHER_PROVIDER、REVIEWER_PROVIDER、CHITCHAT_PROVIDER、
   EVALUATION_PROVIDER。
2. 检索类（不在本模块）：Embedding 由 app/rag/vector_store.py 按
   EMBEDDING_PROVIDER 构造；Rerank 由 Milvus 服务端提供。
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import Any

from langchain.chat_models import init_chat_model

from app.core.config import settings


def build_chat_model(
    provider: str | None = None,
    *,
    max_tokens: int | None = None,
    max_retries: int | None = None,
):
    """构造生成类模型，通道由调用点显式传入的 provider 决定。

    没有全局回退：provider 为 None 或空字符串时直接报错，避免漏配的
    节点静默走成别的厂商。每个使用点在 config.LLMSettings 里有独立字段。

    max_tokens 仅 RAG 条款整理会传：整篇 PDF 转 Markdown 需要大输出预算。
    其余节点不传，使用模型默认输出长度。

    max_retries 可限制 OpenAI 兼容端点的 SDK 自动重试次数；受控评测传 0，
    确保每题最多发起一次供应商请求。
    """
    llm = settings.llm
    chosen = provider.strip() if isinstance(provider, str) else ""
    if not chosen:
        raise ValueError(
            "生成类模型通道未配置：每个使用点必须显式传入对应的 *_PROVIDER"
        )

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
        if not settings.dashscope.api_key or not settings.dashscope.base_url:
            raise ValueError(
                "dashscope 通道需要 DASHSCOPE_API_KEY 与 DASHSCOPE_BASE_URL"
            )
        kwargs = {
            "model": llm.dashscope_chat_model,
            "model_provider": "deepseek",
            "api_key": settings.dashscope.api_key,
            "base_url": settings.dashscope.base_url,
            # 百炼专用：关闭思考。原生 Ollama 不认识该字段，故只在此分支传。
            "extra_body": {"thinking": {"type": "disabled"}},
        }
        if max_retries is not None:
            if type(max_retries) is not int or max_retries < 0:
                raise ValueError("max_retries must be a nonnegative integer")
            kwargs["max_retries"] = max_retries
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens

    else:
        # 填错开关时立即暴露，避免静默走成别的分支
        raise ValueError(
            f"模型通道只支持 ollama / dashscope，当前为 {chosen!r}"
        )

    return init_chat_model(**kwargs)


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
