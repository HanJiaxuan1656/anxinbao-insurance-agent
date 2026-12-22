from contextlib import AsyncExitStack, asynccontextmanager
import asyncio
import sys

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn

from app.agents.orchestrator import init_insurance_orchestrator
from app.core.capabilities import capabilities
from app.core.tracing import RequestTracing
from app.core.config import settings
from app.core.exceptions import ApplicationError
from app.core.logging import configure_logging, get_logger
from app.infra.checkpointer import (
    close_checkpointer,
    init_checkpointer,
)
from app.modules.chat.router import router as chat_router
from app.modules.chat_thread.router import router as chat_thread_router

# 初始化日志系统
configure_logging(settings.logging.level)
logger = get_logger(__name__)


async def _supervise(name, initialize):
    delay = 1
    reported = False
    while True:
        try:
            async with asyncio.timeout(30):
                await initialize()
            if not reported:
                logger.info("AI 组件就绪", component=name)
                reported = True
            if name != "rag":
                return
            delay = 1
            await asyncio.sleep(15)
        except Exception as exc:
            reported = False
            if name == "rag":
                capabilities.retrieval = False
            logger.warning("AI 初始化暂不可用", component=name, kind=type(exc).__name__, retry=delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.infra.database import check_database, close_database
    from app.infra.thread_coordination import close_coordination_pool
    from app.rag import close_rag, init_rag

    async with AsyncExitStack() as resources:
        resources.push_async_callback(close_database)
        await check_database()
        get_jwt_secret()
        app.state.agent = None
        app.state.checkpointer = None
        capabilities.retrieval = False
        capabilities.retry_at = 0.0
        resources.push_async_callback(close_coordination_pool)
        resources.push_async_callback(close_checkpointer)
        resources.push_async_callback(close_rag)

        async def start_chat():
            async with AsyncExitStack() as attempt:
                saver = await init_checkpointer()
                app.state.checkpointer = saver
                graph = init_insurance_orchestrator(saver, resources=attempt)
                resources.push_async_callback(attempt.pop_all().aclose)
                app.state.agent = graph

        async def start_rag():
            target = await init_rag()
            if not await target.available():
                raise RuntimeError("尚无可检索的集合")
            app.state.rag_retriever = target
            capabilities.retrieval = True

        key = settings.dashscope.api_key.strip()
        llm = settings.llm
        local = all((getattr(llm, name + "_provider") or llm.provider) == "ollama"
                    for name in ("route", "advisor", "claim", "handoff", "chitchat"))
        tasks = []
        if key or local:
            tasks.append(asyncio.create_task(_supervise("chat", start_chat)))
        if key:
            tasks.append(asyncio.create_task(_supervise("rag", start_rag)))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            capabilities.retrieval = None
            capabilities.retry_at = 0.0
            app.state.agent = None
            app.state.checkpointer = None


#初始化fastapi
app = FastAPI(
    title=settings.app.name,
    debug=settings.app.debug,
    lifespan=lifespan
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.app.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)
app.add_middleware(RequestTracing)

from app.modules.product.router import router as product_router
from app.modules.pricing.router import router as pricing_router
from app.modules.insurance_plan.router import router as insurance_plan_router
from app.modules.policy.router import router as policy_router
from app.modules.order.router import router as order_router
from app.modules.claim.agent_router import router as agent_claim_router
from app.modules.claim.router import router as claim_router
from app.modules.human_ticket.router import router as human_ticket_router
from app.modules.human_ticket.agent_router import router as agent_ticket_router
from app.modules.auth.router import router as auth_router
from app.modules.auth.security import get_jwt_secret
from app.modules.profile_router import router as profile_assets_router


# 统一处理异常信息，返回对应的错误状态码和错误信息
@app.exception_handler(ApplicationError)
async def handle_application_error(
    request: Request,
    exc: ApplicationError, # 捕获到的异常（这里用自定义异常基类捕获，所有业务异常都会匹配到）
) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code, # 异常中自带status
        content={
            "code": exc.code,        # 异常中自带code
            "message": exc.message,  # 异常中自带message
        },
    )


@app.exception_handler(StarletteHTTPException)
async def handle_http_exception(
    request: Request,
    exc: StarletteHTTPException,
) -> JSONResponse:
    message = exc.detail if isinstance(exc.detail, str) else "请求处理失败"
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "code": f"http_{exc.status_code}",
            "message": message,
            "detail": jsonable_encoder(exc.detail),
        },
        headers=exc.headers,
    )


@app.exception_handler(RequestValidationError)
async def handle_validation_error(
    request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    errors = jsonable_encoder(exc.errors())
    return JSONResponse(
        status_code=422,
        content={
            "code": "validation_error",
            "message": "请求参数校验失败",
            "detail": errors,
        },
    )


# 创建 app 后注册路由
app.include_router(auth_router)
app.include_router(profile_assets_router)
app.include_router(product_router)
app.include_router(pricing_router)
app.include_router(insurance_plan_router)
app.include_router(policy_router)
app.include_router(order_router)
app.include_router(claim_router)
app.include_router(agent_claim_router)
app.include_router(chat_thread_router)
app.include_router(chat_router)
app.include_router(human_ticket_router)
app.include_router(agent_ticket_router)

@app.get("/ready")
async def readiness():
    from app.infra.database import check_database
    try:
        async with asyncio.timeout(3):
            await check_database()
    except Exception:
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return {"status": "ready"}


@app.get("/api/v1/capabilities")
async def capability_status(request: Request):
    return capabilities.snapshot(request.app)


@app.get("/health", summary="健康检测接口")
async def health_check() -> dict[str, str]:
    logger.info("执行健康检查")
    return {"status": "ok"}


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host=settings.app.host,
        port=settings.app.port,
        reload=False,
        loop= "asyncio:SelectorEventLoop" if sys.platform == "win32" else "auto",
    )
