"""跨 worker 的会话运行互斥，复用受控连接池并在释放前显式解锁。"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from hashlib import blake2b
from typing import Any
from uuid import UUID
from weakref import WeakKeyDictionary

import anyio
from psycopg import Error as PsycopgError
from psycopg_pool import AsyncConnectionPool

from app.core.config import settings
from app.core.exceptions import ApplicationError
from app.core.logging import get_logger

logger = get_logger(__name__)

_coordination_pool: AsyncConnectionPool | None = None
_pool_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    WeakKeyDictionary()
)
_lock_semaphores: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
    WeakKeyDictionary()
)


def _get_pool_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _pool_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _pool_locks[loop] = lock
    return lock


def _coordination_limit() -> int:
    """显式读取独立协调连接池上限，不再随业务连接池成倍联动放大。"""
    return max(1, settings.db.coordination_pool_size)


def _get_lock_semaphore() -> asyncio.Semaphore:
    """按当前事件循环限流并发会话锁连接数，防止高并发打满 PostgreSQL max_connections。"""
    loop = asyncio.get_running_loop()
    sem = _lock_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(_coordination_limit())
        _lock_semaphores[loop] = sem
    return sem


async def _ensure_coordination_pool() -> AsyncConnectionPool:
    global _coordination_pool
    if _coordination_pool is not None and not _coordination_pool.closed:
        return _coordination_pool
    async with _get_pool_lock():
        if _coordination_pool is not None and not _coordination_pool.closed:
            return _coordination_pool
        pool = AsyncConnectionPool(
            conninfo=settings.db.checkpoint_url,
            min_size=0,
            max_size=_coordination_limit(),
            kwargs={"autocommit": True, "prepare_threshold": None},
            open=False,
        )
        await pool.open()
        await pool.wait()
        _coordination_pool = pool
        return pool


async def close_coordination_pool() -> None:
    """应用关闭时释放会话协调连接池。"""
    global _coordination_pool
    pool, _coordination_pool = _coordination_pool, None
    if pool is not None and not pool.closed:
        await pool.close()
        logger.info("会话协调连接池已关闭")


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


async def _try_lock(connection: Any, key: int) -> bool:
    cursor = await connection.execute("SELECT pg_try_advisory_lock(%s)", (key,))
    row = await cursor.fetchone()
    return bool(row and row[0])


@asynccontextmanager
async def _ephemeral_connection(
    connector: Callable[..., Any],
    timeout: int,
) -> AsyncIterator[Any]:
    connection = None
    try:
        try:
            connection = await connector(
                settings.db.checkpoint_url,
                autocommit=True,
                prepare_threshold=None,
                connect_timeout=timeout,
            )
        except PsycopgError as exc:
            raise ThreadCoordinationUnavailableError from exc
        yield connection
    finally:
        if connection is not None:
            with anyio.CancelScope(shield=True):
                await connection.close()


@asynccontextmanager
async def thread_operation(
    thread_id: UUID,
    *,
    connector: Callable[..., Any] | None = None,
) -> AsyncIterator[None]:
    """以 PostgreSQL session advisory lock 拒绝同会话的重叠写操作。

    默认复用专用协调连接池并在结束时显式执行 `pg_advisory_unlock`；
    解锁失败或取消时关闭坏连接避免脏锁回池。测试可显式传入 `connector`。
    """
    semaphore = _get_lock_semaphore()
    timeout = max(1, settings.db.pool_timeout)
    try:
        await asyncio.wait_for(semaphore.acquire(), timeout=timeout)
    except TimeoutError as exc:
        logger.warning("等待会话互斥连接槽位超时", thread_id=str(thread_id))
        raise ThreadCoordinationUnavailableError from exc

    key = _lock_key(thread_id)
    try:
        if connector is not None:
            async with _ephemeral_connection(connector, timeout) as connection:
                try:
                    acquired = await _try_lock(connection, key)
                except PsycopgError as exc:
                    logger.exception("获取会话运行锁失败", thread_id=str(thread_id))
                    raise ThreadCoordinationUnavailableError from exc
                if not acquired:
                    raise ThreadBusyError
                yield
            return

        try:
            pool = await _ensure_coordination_pool()
            async with pool.connection(timeout=timeout) as connection:
                acquired = False
                try:
                    acquired = await _try_lock(connection, key)
                except PsycopgError as exc:
                    logger.exception("获取会话运行锁失败", thread_id=str(thread_id))
                    raise ThreadCoordinationUnavailableError from exc
                if not acquired:
                    raise ThreadBusyError
                try:
                    yield
                finally:
                    with anyio.CancelScope(shield=True):
                        try:
                            await connection.execute("SELECT pg_advisory_unlock(%s)", (key,))
                        except Exception:
                            logger.warning("释放会话锁失败，丢弃连接避免脏锁", thread_id=str(thread_id))
                            await connection.close()
        except (ThreadBusyError, ThreadCoordinationUnavailableError):
            raise
        except PsycopgError as exc:
            logger.exception("获取会话运行锁连接池失败", thread_id=str(thread_id))
            raise ThreadCoordinationUnavailableError from exc
    finally:
        semaphore.release()
