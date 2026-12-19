"""Per-process capability state for the single FastAPI lifespan."""
from fastapi import HTTPException


class Capabilities:
    # None outside a running server (standalone agents manage their own dependencies).
    retrieval: bool | None = None

    def snapshot(self, app):
        return {"chat": getattr(app.state, "agent", None) is not None,
                "retrieval": self.retrieval is True}


capabilities = Capabilities()


def require_agent(request):
    agent = getattr(request.app.state, "agent", None)
    if agent is None:
        raise HTTPException(503, "智能顾问暂不可用，请稍后重试。可在个人中心查询保单或申请理赔。")
    return agent
