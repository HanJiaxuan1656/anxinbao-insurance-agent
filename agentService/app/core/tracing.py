"""ASGI request context and LLM/tool observability across streaming responses."""

import re
from time import perf_counter
from typing import Any
from uuid import uuid4

from langchain_core.callbacks import BaseCallbackHandler
from structlog.contextvars import bound_contextvars

from app.core.logging import get_logger

logger = get_logger(__name__)

_SAFE_REQUEST_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _resolve_request_id(scope: dict[str, Any]) -> str:
    for name, value in scope.get("headers") or ():
        if name.lower() == b"x-request-id":
            candidate = value.decode("latin-1", errors="ignore").strip()
            if _SAFE_REQUEST_ID.fullmatch(candidate):
                return candidate
            break
    return uuid4().hex


class RequestTracing:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = perf_counter()
        request_id = _resolve_request_id(scope)
        status = 500

        async def traced_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message.setdefault("headers", []).append((b"x-request-id", request_id.encode()))
            await send(message)

        with bound_contextvars(request_id=request_id):
            try:
                await self.app(scope, receive, traced_send)
            finally:
                logger.info(
                    "http",
                    route=getattr(scope.get("route"), "path", "unknown"),
                    status=status,
                    elapsed_ms=round((perf_counter() - started) * 1000, 2),
                )


class ToolTiming(BaseCallbackHandler):
    run_inline = True

    def __init__(self):
        self.starts: dict[Any, tuple[float, str]] = {}
        self.llm_starts: dict[Any, tuple[float, float | None]] = {}

    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        self.llm_starts[run_id] = (perf_counter(), None)

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self.llm_starts[run_id] = (perf_counter(), None)

    def on_llm_new_token(self, token, *, run_id, **kwargs):
        entry = self.llm_starts.get(run_id)
        if entry is not None and entry[1] is None and token:
            started, _ = entry
            self.llm_starts[run_id] = (started, round((perf_counter() - started) * 1000, 2))

    def on_llm_end(self, response, *, run_id, **kwargs):
        entry = self.llm_starts.pop(run_id, None)
        if entry is None:
            return
        started, ttft_ms = entry
        usage = self._extract_token_usage(response)
        logger.info(
            "agent_llm",
            elapsed_ms=round((perf_counter() - started) * 1000, 2),
            ttft_ms=ttft_ms,
            **usage,
        )

    @staticmethod
    def _extract_token_usage(response: Any) -> dict[str, int]:
        llm_output = getattr(response, "llm_output", None)
        if isinstance(llm_output, dict):
            token_usage = llm_output.get("token_usage") or llm_output.get("usage")
            if isinstance(token_usage, dict):
                prompt = token_usage.get("prompt_tokens") or token_usage.get("input_tokens")
                completion = token_usage.get("completion_tokens") or token_usage.get("output_tokens")
                result: dict[str, int] = {}
                if isinstance(prompt, int):
                    result["input_tokens"] = prompt
                if isinstance(completion, int):
                    result["output_tokens"] = completion
                if result:
                    return result
        for gen_list in getattr(response, "generations", None) or ():
            for gen in gen_list:
                msg = getattr(gen, "message", None)
                meta = getattr(msg, "usage_metadata", None)
                if isinstance(meta, dict):
                    result = {}
                    if isinstance(meta.get("input_tokens"), int):
                        result["input_tokens"] = meta["input_tokens"]
                    if isinstance(meta.get("output_tokens"), int):
                        result["output_tokens"] = meta["output_tokens"]
                    if result:
                        return result
        return {}

    def on_llm_error(self, error, *, run_id=None, **kwargs):
        if run_id is not None:
            self.llm_starts.pop(run_id, None)
        from app.core.capabilities import capabilities

        if isinstance(error, Exception):
            capabilities.pause_chat()
            logger.warning("模型调用失败", kind=type(error).__name__)

    def on_tool_start(self, serialized, input_str, *, run_id, **kwargs):
        self.starts[run_id] = (perf_counter(), (serialized or {}).get("name", "unknown"))

    def _finish(self, run_id, error=None):
        info = self.starts.pop(run_id, None)
        if info:
            start, name = info
            logger.info(
                "agent_tool",
                tool=name,
                error=error,
                elapsed_ms=round((perf_counter() - start) * 1000, 2),
            )

    def on_tool_end(self, output, *, run_id, **kwargs):
        self._finish(run_id)

    def on_tool_error(self, error, *, run_id, **kwargs):
        self._finish(run_id, type(error).__name__)
