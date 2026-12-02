from hashlib import sha256
import json
import re
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.product.models import Product
from app.rag.models import ClauseRevision, ParentChunk
from app.rag.pdf_provenance import ORIGINAL_PROVENANCE_VERSION


_EXTRACTOR_VERSION = "pypdf:7.0.1"
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and _SHA256_PATTERN.fullmatch(value) is not None


def _is_original_page(parent: ParentChunk) -> bool:
    """Validate literal bytes in Python, without a PostgreSQL crypto extension."""
    content = getattr(parent, "content", None)
    page_number = getattr(parent, "page_number", None)
    digest = getattr(parent, "page_text_sha256", None)
    return (
        getattr(parent, "revision_id", None) is not None
        and getattr(parent, "provenance_version", None) == ORIGINAL_PROVENANCE_VERSION
        and getattr(parent, "extractor_version", None) == _EXTRACTOR_VERSION
        and _is_sha256(getattr(parent, "source_sha256", None))
        and type(page_number) is int and page_number > 0
        and isinstance(content, str) and bool(content.strip())
        and _is_sha256(digest)
        and sha256(content.encode("utf-8")).hexdigest() == digest
    )


def _validate_original_revision(revision: ClauseRevision, parents: list[ParentChunk]) -> None:
    page_count = getattr(revision, "page_count", None)
    if (getattr(revision, "provenance_version", None) != ORIGINAL_PROVENANCE_VERSION
            or getattr(revision, "extractor_version", None) != _EXTRACTOR_VERSION
            or type(page_count) is not int or page_count < 1
            or revision.parent_count != page_count
            or type(revision.child_count) is not int or revision.child_count < 1
            or not _is_sha256(revision.source_sha256) or not _is_sha256(revision.content_sha256)):
        raise ValueError("条款版本缺少完整有效的 PDF 原文溯源信息，禁止发布")
    if len(parents) != page_count:
        raise ValueError("条款版本父块数量不完整，禁止发布")
    for parent in parents:
        if (not _is_original_page(parent) or parent.product_id != revision.product_id
                or parent.revision_id != revision.id or parent.clause_name != revision.clause_name
                or parent.source_sha256 != revision.source_sha256
                or parent.provenance_version != revision.provenance_version
                or parent.extractor_version != revision.extractor_version):
            raise ValueError("条款页面原文或溯源信息校验失败，禁止发布")
    ordered = sorted(parents, key=lambda parent: parent.page_number)
    if [parent.page_number for parent in ordered] != list(range(1, page_count + 1)):
        raise ValueError("条款物理页必须完整、连续且不重复，禁止发布")
    manifest = [(parent.page_number, parent.page_text_sha256) for parent in ordered]
    digest = sha256(json.dumps(manifest, separators=(",", ":")).encode("utf-8")).hexdigest()
    if digest != revision.content_sha256:
        raise ValueError("条款页面清单摘要校验失败，禁止发布")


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

    @staticmethod
    def _current_chunks():
        return (select(ParentChunk)
                .join(Product, ParentChunk.product_id == Product.id)
                .join(ClauseRevision, ClauseRevision.id == ParentChunk.revision_id)
                .where(
                    ParentChunk.revision_id == Product.active_clause_revision_id,
                    ClauseRevision.product_id == Product.id,
                    ClauseRevision.clause_name == Product.clause_name,
                    ParentChunk.clause_name == ClauseRevision.clause_name,
                    ClauseRevision.provenance_version == ORIGINAL_PROVENANCE_VERSION,
                    ClauseRevision.extractor_version == _EXTRACTOR_VERSION,
                    ClauseRevision.page_count > 0,
                    ClauseRevision.parent_count == ClauseRevision.page_count,
                    ParentChunk.source_sha256 == ClauseRevision.source_sha256,
                    ParentChunk.provenance_version == ClauseRevision.provenance_version,
                    ParentChunk.extractor_version == ClauseRevision.extractor_version,
                    ParentChunk.page_number > 0,
                    ParentChunk.page_number <= ClauseRevision.page_count,
                    Product.status == "active",
                ).execution_options(populate_existing=True))

    async def list_active_parent_ids(self, product_id: int) -> list[str]:
        statement = self._current_chunks().where(
            Product.id == product_id
        ).order_by(ParentChunk.id)
        return [str(parent.id) for parent in (await self.session.scalars(statement)).all()
                if _is_original_page(parent)]

    async def list_current_by_ids(
        self, ids: list[str], *, lock_products: bool = False,
    ) -> list[ParentChunk]:
        if not ids:
            return []
        if lock_products:
            # Lock products first, then issue a fresh current-revision query.
            # A concurrent publisher may have committed while this lock waited.
            products = select(ParentChunk.product_id).where(ParentChunk.id.in_(ids))
            await self.session.execute(
                select(Product.id).where(Product.id.in_(products))
                .order_by(Product.id).with_for_update(read=True)
            )
        result = await self.session.scalars(
            self._current_chunks().where(ParentChunk.id.in_(ids))
        )
        return [parent for parent in result.all() if _is_original_page(parent)]

    async def publish_revision(
        self, product_id: int, revision_id: UUID, *,
        expected_active_revision_id: UUID | None, clause_name: str,
    ) -> None:
        """Compare-and-swap publication inside the caller's transaction."""
        product = (await self.session.scalars(
            select(Product).where(Product.id == product_id).with_for_update()
            .execution_options(populate_existing=True)
        )).one_or_none()
        revision = (await self.session.scalars(
            select(ClauseRevision).where(
                ClauseRevision.id == revision_id, ClauseRevision.product_id == product_id,
                ClauseRevision.clause_name == clause_name,
            ).execution_options(populate_existing=True)
        )).one_or_none()
        if (product is None or revision is None or product.clause_name != clause_name
                or product.active_clause_revision_id != expected_active_revision_id):
            raise ValueError("产品或生效条款版本已变化，请重新读取产品后导入")
        parents = list((await self.session.scalars(
            select(ParentChunk).where(ParentChunk.revision_id == revision_id)
            .execution_options(populate_existing=True)
        )).all())
        _validate_original_revision(revision, parents)
        product.active_clause_revision_id = revision_id
        await self.session.flush()
