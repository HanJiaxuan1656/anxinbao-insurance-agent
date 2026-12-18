"""跨 worker 的会话运行互斥，不占用业务或 Checkpointer 连接池，并限制并发裸连接上限。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import blake2b
from uuid import UUID
from weakref import WeakKeyDictionary

import anyio
from psycopg import AsyncConnection, Error as PsycopgError

from app.core.config import settings
from app.core.exceptions import ApplicationError
from app.core.logging import get_logger

logger = get_logger(__name__)

_lock_semaphores: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    WeakKeyDictionary()
)


def _get_lock_semaphore() -> asyncio.Semaphore:
    """按当前事件循环限流并发会话锁连接数，防止高并发打满 PostgreSQL max_connections。"""
    loop = asyncio.get_running_loop()
    sem = _lock_semaphores.get(loop)
    if sem is None:
        limit = max(16, (settings.db.pool_size + settings.db.max_overflow) * 2)
        sem = asyncio.Semaphore(limit)
        _lock_semaphores[loop] = sem
    return sem


class ThreadBusyError(ApplicationError):
    status_code = 409
    code = "CHAT_THREAD_BUSY"
    message = "该会话正在处理请求，请稍后重试"


class ThreadCoordinationUnavailableError(ApplicationError):
    status_code = 503
    code = "CHAT_THREAD_COORDINATION_UNAVAILABLE"
    message = "会话服务暂时不可用，请稍后重试"


def _lock_key(thread_id: UUID) -> int:
    digest = blake2b(thread_id.bytes, digest_size=8, person=b"hm.chat").digest()
    return int.from_bytes(digest, byteorder="big", signed=True)


@asynccontextmanager
async def thread_operation(thread_id: UUID) -> AsyncIterator[None]:
    """以 PostgreSQL session advisory lock 拒绝同会话的重叠写操作。

    锁使用专用连接，避免长 SSE 占满业务池或导致 Saver 借不到连接；
    同时通过进程内信号量限制并发会话锁连接总数，结束时关闭整个连接，防止 session 锁泄漏。
    """
    semaphore = _get_lock_semaphore()
    timeout = max(1, settings.db.pool_timeout)
    try:
        await asyncio.wait_for(semaphore.acquire(), timeout=timeout)
    except TimeoutError as exc:
        logger.warning("等待会话互斥连接槽位超时", thread_id=str(thread_id))
        raise ThreadCoordinationUnavailableError from exc

    connection = None
    try:
        try:
            connection = await AsyncConnection.connect(
                settings.db.checkpoint_url,
                autocommit=True,
                prepare_threshold=None,
                connect_timeout=timeout,
            )
            cursor = await connection.execute(
                "SELECT pg_try_advisory_lock(%s)", (_lock_key(thread_id),)
            )
            row = await cursor.fetchone()
        except PsycopgError as exc:
            logger.exception("获取会话运行锁失败", thread_id=str(thread_id))
            raise ThreadCoordinationUnavailableError from exc

        if row is None or not row[0]:
            raise ThreadBusyError
        yield
    finally:
        try:
            if connection is not None:
                # Shield against ASGI disconnect cancellation until the lock session closes.
                with anyio.CancelScope(shield=True):
                    await connection.close()
        finally:
            semaphore.release()
