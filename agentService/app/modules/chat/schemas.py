from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator


MAX_CHAT_MESSAGE_LENGTH = 4000


class ChatRequest(BaseModel):
    """基础对话请求：普通消息或对上一次 interrupt 的确认结果"""

    thread_id: UUID
    message: str | None = Field(default=None, min_length=1, max_length=MAX_CHAT_MESSAGE_LENGTH)
    decision: dict[str, Any] | None = None

    @field_validator("message", mode="before")
    @classmethod
    def normalize_message(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @model_validator(mode="after")
    def require_message_or_decision(self) -> "ChatRequest":
        if not self.message and not self.decision:
            raise ValueError("message 或 decision 至少提供一个")
        if self.decision is not None:
            action = self.decision.get("action")
            if action not in ("approve", "reject", "discard"):
                raise ValueError("decision.action 必须是 approve、reject 或 discard")
            if action == "reject" and not str(
                self.decision.get("reject_reason") or ""
            ).strip():
                raise ValueError("继续调整时必须提供 reject_reason")
            payload = self.decision.get("payload")
            if payload is not None and not isinstance(payload, dict):
                raise ValueError("decision.payload 必须是对象")
        return self
