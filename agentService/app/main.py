from contextlib import AsyncExitStack, asynccontextmanager
from app.agents.orchestrator import init_insurance_orchestrator
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.logging import configure_logging, get_logger
import uvicorn

from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
from app.modules.chat_thread.router import router as chat_thread_router
from app.modules.chat.router import router as chat_router
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.exceptions import ApplicationError
import sys
from app.infra.checkpointer import (
    close_checkpointer,
    init_checkpointer,
)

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
    allow_origins=[
        "http://127.0.0.1:5173",
        "http://localhost:5173",
    ],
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

# 创建 app 后注册路由
app.include_router(auth_router)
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
