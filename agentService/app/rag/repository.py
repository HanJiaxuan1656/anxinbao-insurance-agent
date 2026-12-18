from datetime import datetime, timedelta, timezone
import json
from uuid import UUID

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.rag.models import ParentChunk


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
    ) -> int:
        """安全清理未被 rag_ingestion_manifest 引用且超过宽限期的历史孤儿父块。"""
        manifest_rows = (
            await self.session.execute(
                text("SELECT product_id, parent_counts FROM rag_ingestion_manifest")
            )
        ).mappings()
        active_ids: set[UUID] = set()
        for row in manifest_rows:
            counts = row.get("parent_counts")
            if isinstance(counts, str):
                try:
                    counts = json.loads(counts)
                except ValueError:
                    continue
            if not isinstance(counts, dict):
                continue
            for key in counts:
                try:
                    active_ids.add(UUID(str(key)))
                except (TypeError, ValueError):
                    continue

        cutoff = datetime.now(timezone.utc) - timedelta(hours=max(0, older_than_hours))
        stmt = delete(ParentChunk).where(ParentChunk.created_at <= cutoff)
        if product_ids:
            stmt = stmt.where(ParentChunk.product_id.in_(product_ids))
        if active_ids:
            stmt = stmt.where(ParentChunk.id.not_in(active_ids))
        result = await self.session.execute(stmt)
        return int(result.rowcount or 0)