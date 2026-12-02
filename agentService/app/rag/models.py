from uuid import UUID

from sqlalchemy import ARRAY, BigInteger, CheckConstraint, ForeignKey, ForeignKeyConstraint, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, CreateAtMixin


class ClauseRevision(Base, CreateAtMixin):
    """Immutable prepared clause snapshot; publication is a product pointer."""

    __tablename__ = "clause_revisions"
    __table_args__ = (
        UniqueConstraint("id", "product_id", name="uq_clause_revisions_id_product"),
        CheckConstraint("parent_count > 0 AND child_count > 0", name="chk_clause_revision_counts"),
        CheckConstraint(
            "(provenance_version IS NULL AND extractor_version IS NULL AND page_count IS NULL) OR "
            "(provenance_version IS NOT NULL AND extractor_version IS NOT NULL AND page_count IS NOT NULL "
            "AND provenance_version = 'pdf_text_v1' AND extractor_version = 'pypdf:7.0.1' "
            "AND page_count > 0 AND parent_count = page_count "
            "AND source_sha256 ~ '^[0-9a-f]{64}$' AND content_sha256 ~ '^[0-9a-f]{64}$')",
            name="chk_clause_revision_pdf_provenance",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    product_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("products.id"))
    clause_name: Mapped[str] = mapped_column(String(300))
    source_sha256: Mapped[str] = mapped_column(String(64))
    content_sha256: Mapped[str] = mapped_column(String(64))
    # All NULL denotes a preserved pre-provenance revision, never current evidence.
    provenance_version: Mapped[str | None] = mapped_column(String(30))
    extractor_version: Mapped[str | None] = mapped_column(String(60))
    page_count: Mapped[int | None] = mapped_column(Integer)
    parent_count: Mapped[int] = mapped_column(Integer)
    child_count: Mapped[int] = mapped_column(Integer)


class ParentChunk(Base, CreateAtMixin):
    """父知识块"""

    __tablename__ = "parent_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["revision_id", "product_id"],
            ["clause_revisions.id", "clause_revisions.product_id"],
            name="fk_parent_chunks_revision_product",
        ),
        UniqueConstraint("revision_id", "page_number", name="uq_parent_chunks_revision_page"),
        CheckConstraint(
            "(source_sha256 IS NULL AND page_number IS NULL AND page_text_sha256 IS NULL "
            "AND provenance_version IS NULL AND extractor_version IS NULL) OR "
            "(source_sha256 IS NOT NULL AND page_number IS NOT NULL AND page_text_sha256 IS NOT NULL "
            "AND provenance_version IS NOT NULL AND extractor_version IS NOT NULL AND revision_id IS NOT NULL "
            "AND provenance_version = 'pdf_text_v1' AND extractor_version = 'pypdf:7.0.1' "
            "AND page_number > 0 AND length(content) > 0 "
            "AND source_sha256 ~ '^[0-9a-f]{64}$' AND page_text_sha256 ~ '^[0-9a-f]{64}$')",
            name="chk_parent_chunk_pdf_provenance",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
    )
    product_id: Mapped[int] = mapped_column(BigInteger)
    # NULL is reserved for unverified pre-migration historical rows.
    revision_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    clause_name: Mapped[str] = mapped_column(String(300))
    section_path: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        default=list,
    )
    content: Mapped[str] = mapped_column(Text)
    source_sha256: Mapped[str | None] = mapped_column(String(64))
    page_number: Mapped[int | None] = mapped_column(Integer)
    page_text_sha256: Mapped[str | None] = mapped_column(String(64))
    provenance_version: Mapped[str | None] = mapped_column(String(30))
    extractor_version: Mapped[str | None] = mapped_column(String(60))
