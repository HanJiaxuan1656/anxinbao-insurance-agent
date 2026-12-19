"""ASGI request context stays bound through the last SSE frame."""
from time import perf_counter
from uuid import uuid4

from langchain_core.callbacks import BaseCallbackHandler
from structlog.contextvars import bound_contextvars

from app.core.logging import get_logger

logger = get_logger(__name__)


class RequestTracing:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = perf_counter()
        request_id = uuid4().hex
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
                logger.info("http", route=getattr(scope.get("route"), "path", "unknown"),
                            status=status, elapsed_ms=round((perf_counter() - started) * 1000, 2))


class ToolTiming(BaseCallbackHandler):
    run_inline = True

    def __init__(self):
        self.starts = {}

    def on_llm_error(self, error, **kwargs):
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
            logger.info("agent_tool", tool=name, error=error,
                        elapsed_ms=round((perf_counter() - start) * 1000, 2))

    def on_tool_end(self, output, *, run_id, **kwargs):
        self._finish(run_id)

    def on_tool_error(self, error, *, run_id, **kwargs):
        self._finish(run_id, type(error).__name__)
