"""Per-process capability state for the single FastAPI lifespan."""
from time import monotonic

from fastapi import HTTPException


class Capabilities:
    # None outside a running server (standalone agents manage their own dependencies).
    retrieval: bool | None = None

    retry_at = 0.0

    def pause_chat(self):
        if self.retrieval is not None:
            self.retry_at = monotonic() + 15

    def snapshot(self, app):
        return {"chat": getattr(app.state, "agent", None) is not None and monotonic() >= self.retry_at,
                "retrieval": self.retrieval is True}


capabilities = Capabilities()


def require_agent(request):
    agent = getattr(request.app.state, "agent", None)
    if agent is None or monotonic() < capabilities.retry_at:
        raise HTTPException(503, "智能顾问暂不可用，请稍后重试。可在个人中心查询保单或申请理赔。")
    return agent
