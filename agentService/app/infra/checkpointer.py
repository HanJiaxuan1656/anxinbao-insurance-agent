from typing import Any
from uuid import UUID

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# 0.按需创建 checkpointer 专用连接池（避免模块导入期产生副作用）
checkpoint_pool: AsyncConnectionPool | None = None


def _new_pool() -> AsyncConnectionPool:
    min_size = settings.db.checkpoint_pool_min_size
    max_size = max(min_size, settings.db.checkpoint_pool_max_size)
    return AsyncConnectionPool(
        conninfo=settings.db.checkpoint_url,
        min_size=min_size,  # 池最小连接数
        max_size=max_size,  # 池最大连接数
        kwargs={
            "autocommit": True,  # 自动提交事务
            "prepare_threshold": 0,  # 不做预准备sql
            "row_factory": dict_row,  # 查询结果以dict返回
        },
        open=False,  # 不自动创建连接
    )


def _ensure_checkpoint_pool() -> AsyncConnectionPool:
    global checkpoint_pool
    if checkpoint_pool is None or getattr(checkpoint_pool, "closed", False):
        checkpoint_pool = _new_pool()
    return checkpoint_pool


async def init_checkpointer() -> AsyncPostgresSaver:
    """初始化checkpointer"""
    pool = _ensure_checkpoint_pool()
    # 1.初始化连接池
    await pool.open()  # 初始化连接
    await pool.wait()  # 等待连接池就绪

    # 2.创建checkpointer
    checkpointer = AsyncPostgresSaver(pool)
    await checkpointer.setup()
    logger.info("Checkpointer初始化成功")
    return checkpointer


async def close_checkpointer() -> None:
    """关闭Checkpointer连接池"""
    global checkpoint_pool
    pool, checkpoint_pool = checkpoint_pool, None
    if pool is not None and not getattr(pool, "closed", False):
        await pool.close()
        logger.info("Checkpointer连接池已关闭")


async def delete_thread_atomically(
    thread_id: UUID,
    user_id: int,
    checkpointer: AsyncPostgresSaver | None = None,
) -> bool:
    """在同一连接和事务中删除会话及历史，任何一步失败都会一起回滚。

    调用方需持有 thread_operation，避免删除与该会话的 Agent 运行重叠。
    使用 Saver 自身的删除 API，避免在业务代码中复制其内部表结构。
    """
    pool = _ensure_checkpoint_pool()
    async with pool.connection() as connection:
        async with connection.transaction():
            cursor = await connection.execute(
                "SELECT id FROM chat_threads "
                "WHERE id = %s AND user_id = %s FOR UPDATE",
                (thread_id, user_id),
            )
            if await cursor.fetchone() is None:
                return False

            serde = getattr(checkpointer, "serde", None)
            transactional_saver = (
                AsyncPostgresSaver(connection, serde=serde)
                if serde is not None
                else AsyncPostgresSaver(connection)
            )
            await transactional_saver.adelete_thread(str(thread_id))
            await connection.execute(
                "DELETE FROM chat_threads WHERE id = %s AND user_id = %s",
                (thread_id, user_id),
            )
        return True


def extract_interrupts(snapshot: Any) -> tuple[Any, ...]:
    """从单个 LangGraph StateSnapshot 中提取待处理中断。"""
    interrupts = tuple(getattr(snapshot, "interrupts", None) or ())
    if interrupts:
        return interrupts
    for task in getattr(snapshot, "tasks", ()) or ():
        task_interrupts = getattr(task, "interrupts", None)
        if task_interrupts:
            return tuple(task_interrupts)
    return ()


async def resolve_pending_interrupts(
    agent: Any,
    config: dict[str, Any],
    snapshot: Any | None = None,
) -> tuple[Any, tuple[Any, ...]]:
    """获取最新状态及挂起中的中断。

    主图节点现已在图内直接写入 additional_info，不再在中断后额外拆分 update 检查点；
    仅保留对历史旧 update 检查点及测试桩的兼容回溯。
    """
    if snapshot is None:
        snapshot = await agent.aget_state(config)
    interrupts = extract_interrupts(snapshot)
    if interrupts:
        return snapshot, interrupts

    next_nodes = tuple(getattr(snapshot, "next", None) or ())
    metadata = getattr(snapshot, "metadata", None) or {}
    if (
        next_nodes
        and metadata.get("source") == "update"
        and callable(getattr(agent, "aget_state_history", None))
    ):
        async for historical in agent.aget_state_history(config, limit=10):
            if tuple(getattr(historical, "next", None) or ()) != next_nodes:
                break
            hist_interrupts = extract_interrupts(historical)
            if hist_interrupts:
                return snapshot, hist_interrupts
            hist_meta = getattr(historical, "metadata", None) or {}
            if hist_meta.get("source") != "update":
                break

    return snapshot, ()
