from datetime import datetime, timedelta, timezone
import json
from uuid import UUID

from sqlalchemy import delete, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.rag.models import ParentChunk


def validated_counts(counts):
    if isinstance(counts, str):
        counts = json.loads(counts)
    if not isinstance(counts, dict) or not counts:
        raise ValueError("缺少有效的条款发布清单")
    for key, count in counts.items():
        if str(UUID(str(key))) != key or type(count) is not int or count < 1:
            raise ValueError("条款清单的父块或向量数量无效")
    return counts


class ParentChunkRepository:

    def __init__(self, session: AsyncSession):
        self.session = session

    async def delete_by_product_id(self, product_id: int) -> None:
        await self.session.execute(
            delete(ParentChunk).where(
                ParentChunk.product_id == product_id
            )
        )

    def add_all(self, parent_chunks: list[ParentChunk]) -> None:
        self.session.add_all(parent_chunks)

    async def published_ids(self, product_id: int) -> list[str]:
        counts = await self.session.scalar(text(
            "SELECT parent_counts FROM rag_ingestion_manifest WHERE product_id=:pid"
        ), {"pid": product_id})
        if counts is None:
            return []
        return list(validated_counts(counts))

    async def list_by_ids(self, ids: list[str]) -> list[ParentChunk]:
        result = await self.session.scalars(
            select(ParentChunk).where(ParentChunk.id.in_(ids))
        )
        return result.all()

    async def prune_orphan_parents(
        self,
        *,
        older_than_hours: int = 24,
        product_ids: list[int] | None = None,
        preview: bool = False,
        purge=None,
    ) -> int:
        if older_than_hours < 1 or product_ids == []:
            raise ValueError("清理必须指定有效范围且宽限至少一小时")
        rows = (await self.session.execute(text(
            "SELECT product_id, parent_counts FROM rag_ingestion_manifest"
        ))).mappings()
        published = {row["product_id"]: validated_counts(row["parent_counts"]) for row in rows}
        targets = set(product_ids or published)
        if not targets or not targets.issubset(published):
            raise ValueError("未发布的产品禁止清理")
        cutoff = datetime.now(timezone.utc) - timedelta(hours=older_than_hours)
        total = 0
        for pid in targets:
            if purge is not None:
                eligible = await self.session.scalar(text("""
                    SELECT updated_at <= :cutoff FROM rag_ingestion_manifest WHERE product_id=:pid
                """), {"cutoff": cutoff, "pid": pid})
                if not eligible:
                    continue
            active = [UUID(key) for key in published[pid]]
            existing = (await self.session.execute(select(func.count()).select_from(ParentChunk).where(
                ParentChunk.product_id == pid, ParentChunk.id.in_(active)
            ))).scalar_one()
            if existing != len(active):
                raise ValueError("已发布父块数量或产品归属异常，停止清理")
            criteria = (ParentChunk.product_id == pid, ParentChunk.created_at <= cutoff,
                        ParentChunk.id.not_in(active))
            if preview:
                query = select(func.count()).select_from(ParentChunk).where(*criteria)
                total += (await self.session.execute(query)).scalar_one()
            else:
                ids = list((await self.session.execute(select(ParentChunk.id).where(*criteria))).scalars())
                if ids and purge is not None:
                    await purge(pid, ids)
                for start in range(0, len(ids), 500):
                    deleted = await self.session.execute(delete(ParentChunk).where(
                        ParentChunk.id.in_(ids[start:start + 500])))
                    total += deleted.rowcount
        return total
