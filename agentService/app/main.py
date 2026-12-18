from contextlib import AsyncExitStack, asynccontextmanager
import sys

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn

from app.agents.orchestrator import init_insurance_orchestrator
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

# 生命周期管理
@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"【{settings.app.name}】应用启动中...")

    from app.infra.database import check_database, close_database
    from app.rag import close_rag, init_rag

    async with AsyncExitStack() as resources:
        # 初始化失败或任意关闭步骤失败时，其余资源仍然执行清理。
        resources.push_async_callback(close_database)
        # 1.检查业务数据库连接
        await check_database()

        # 2.初始化Checkpointer
        resources.push_async_callback(close_checkpointer)
        checkpointer = await init_checkpointer()

        # 3.显式初始化查询资源；导入 app.rag 本身不创建外部连接。
        resources.push_async_callback(close_rag)
        app.state.rag_retriever = await init_rag()

        # 4.初始化保险顾问Agent，并把模型 HTTP 客户端清理挂入应用退出栈
        app.state.agent = init_insurance_orchestrator(
            checkpointer,
            resources=resources,
        )

        # 5.确保 JWT 签名密钥就绪（生产模式缺失直接阻断启动）
        get_jwt_secret()

        try:
            yield
        finally:
            logger.info("应用关闭中... ")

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
)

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
from app.usecases.profile_assets import router as profile_assets_router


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
