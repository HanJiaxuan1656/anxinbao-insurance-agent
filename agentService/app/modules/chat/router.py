import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import StreamingResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent, format_sse_event

from app.core.capabilities import require_agent
from app.core.config import settings
from app.core.rate_limit import enforce_rate_limit
from app.modules.auth.dependencies import get_current_user_id
from app.usecases.factories import build_chat_service

from .schemas import ChatRequest
from .service import ChatService

router = APIRouter(prefix="/api/v1/chat", tags=["与AI对话接口"])
_PING_INTERVAL = 15.0


async def get_chat_service(request: Request) -> AsyncIterator[ChatService]:
    service = build_chat_service(agent=require_agent(request))
    try:
        yield service
    finally:
        await service.aclose()


def _encode_event(event: ServerSentEvent) -> bytes:
    data = event.raw_data
    if data is None and event.data is not None:
        data = json.dumps(jsonable_encoder(event.data), ensure_ascii=False)
    return format_sse_event(
        data_str=data, event=event.event, id=event.id, retry=event.retry,
        comment=event.comment,
    )


async def _encode_stream(
    events: AsyncIterator[ServerSentEvent],
) -> AsyncIterator[bytes]:
    """Emit idle heartbeats without cancelling the model iterator."""
    pending: asyncio.Task | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.create_task(anext(events))
            ready, _ = await asyncio.wait({pending}, timeout=_PING_INTERVAL)
            if not ready:
                yield b": ping\n\n"
                continue
            completed, pending = pending, None
            try:
                event = completed.result()
            except StopAsyncIteration:
                return
            yield _encode_event(event)
    finally:
        with anyio.CancelScope(shield=True):
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            await events.aclose()


class ChatEventSourceResponse(EventSourceResponse):
    """Close a stream if ASGI send fails while it is suspended."""

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()


# FastAPI's SSE marker assumes a generator endpoint. Use a normal coroutine to
# finish validation first, then return an explicitly encoded SSE response.
@router.post(
    "", response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def chat(
    http_request: Request,
    request: ChatRequest,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: ChatService = Depends(get_chat_service),
):
    await enforce_rate_limit(
        http_request,
        f"chat:{user_id}",
        limit=settings.rate_limit.chat_per_minute,
        detail="对话请求过于频繁，请稍后再试",
    )
    events = await service.prepare_chat(user_id, request)
    return ChatEventSourceResponse(
        _encode_stream(events),
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
