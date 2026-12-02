"""Bounded per-thread source snapshots, revalidated against authoritative chunks."""

import asyncio
from copy import deepcopy
from pathlib import Path
from uuid import UUID

from app.agents.evidence import require_original_source, source_snapshot
from app.infra.database import AsyncSessionFactory
from app.rag.repository import ParentChunkRepository


MAX_REUSABLE_SOURCES = 40
_MAX_REUSABLE_PRODUCTS = 8


def archived_pdf_path(source_sha256: str) -> Path:
    """Resolve the authoritative archive lazily, outside import-time startup."""
    from app.rag.pdf_provenance import archived_pdf_path as resolve_archive
    return resolve_archive(source_sha256)


def _is_versioned_source(source: object) -> bool:
    if not isinstance(source, dict):
        return False
    try:
        for name in ("chunk_id", "revision_id"):
            value = source.get(name)
            if not isinstance(value, str) or str(UUID(value)) != value:
                return False
        return source.get("content_hash") == require_original_source(source)['content_hash']
    except (ValueError, TypeError):
        return False


def bounded_source_cache(previous: dict | None, new_sources: dict) -> dict:
    """Keep the most recently updated valid snapshots without sharing state.

    This is storage, not a grant to reuse the source. Even a self-consistent
    snapshot must pass ``refresh_reusable_sources`` before another research run.
    """
    merged = {}
    for sources in (previous or {}, new_sources):
        for source_id, source in sources.items():
            # A replacement, including an invalid one, supersedes the old ref.
            merged.pop(source_id, None)
            if isinstance(source_id, str) and source_id.strip() and _is_versioned_source(source):
                merged[source_id] = deepcopy(source)
    return dict(list(merged.items())[-MAX_REUSABLE_SOURCES:])


async def _current_snapshots(session, chunk_ids: list[str], *, lock_products: bool = False) -> dict:
    chunks = await ParentChunkRepository(session).list_current_by_ids(
        chunk_ids, lock_products=lock_products,
    )
    current = {}
    for chunk in chunks:
        try:
            snapshot = require_original_source(chunk)
        except (ValueError, TypeError):
            continue
        if _is_versioned_source(snapshot) and snapshot["chunk_id"] in chunk_ids:
            current[snapshot["chunk_id"]] = snapshot
    return current


async def refresh_reusable_sources(
    cache: dict, product_ids: list[int], *, session_factory=None,
) -> dict:
    """Reload at most forty chunks for at most eight explicitly named products.

    Return fresh database snapshots only when their product, chunk identity and
    complete content version still match. Database failures intentionally reach
    the caller so it can choose a fresh-research fallback.
    """
    products = list(dict.fromkeys(
        product_id for product_id in product_ids
        if type(product_id) is int and product_id > 0
    ))[:_MAX_REUSABLE_PRODUCTS]
    if not products:
        return {}
    candidates = {
        source_id: source
        for source_id, source in bounded_source_cache(None, cache).items()
        if source["product_id"] in products
    }
    if not candidates:
        return {}

    chunk_ids = list(dict.fromkeys(source["chunk_id"] for source in candidates.values()))
    factory = AsyncSessionFactory if session_factory is None else session_factory
    async with factory() as session:
        current = await _current_snapshots(session, chunk_ids)

    verified = {}
    for source_id, cached in candidates.items():
        snapshot = current.get(cached["chunk_id"])
        if snapshot is not None and snapshot == source_snapshot(cached):
            verified[source_id] = dict(deepcopy(snapshot), reused=True)
    available_hashes = set()
    for source_sha256 in dict.fromkeys(source['source_sha256'] for source in verified.values()):
        try:
            await asyncio.to_thread(archived_pdf_path, source_sha256)
        except (OSError, ValueError):
            continue
        available_hashes.add(source_sha256)
    return {source_id: source for source_id, source in verified.items()
            if source['source_sha256'] in available_hashes}


async def verify_current_evidence_sources(
    sources: dict, *, session=None, session_factory=None, lock_products: bool = False,
) -> None:
    """Reject incomplete, non-current or changed evidence before confirmation/save.

    Every source is checked, including sources beyond the reusable-cache budget.
    A supplied session remains owned by the caller so product locks survive
    verification until its plan-write transaction finishes.
    """
    expected = []
    for source in sources.values():
        if not isinstance(source, dict):
            raise ValueError("条款证据格式无效，请重新研究")
        if not _is_versioned_source(source):
            raise ValueError("条款证据缺少有效块编号、修订编号或内容版本，请重新研究")
        expected.append(source_snapshot(source))
    if not expected:
        return

    chunk_ids = list(dict.fromkeys(item['chunk_id'] for item in expected))
    if session is None:
        factory = AsyncSessionFactory if session_factory is None else session_factory
        async with factory() as owned_session:
            current = await _current_snapshots(owned_session, chunk_ids, lock_products=lock_products)
    else:
        current = await _current_snapshots(session, chunk_ids, lock_products=lock_products)

    for source in expected:
        snapshot = current.get(source['chunk_id'])
        if snapshot is None or snapshot != source:
            raise ValueError("条款证据已删除或发生变更，请重新研究并复核")
    for source_sha256 in dict.fromkeys(source['source_sha256'] for source in expected):
        try:
            await asyncio.to_thread(archived_pdf_path, source_sha256)
        except (OSError, ValueError) as error:
            raise ValueError('条款PDF归档缺失或发生变更，请重新研究并复核') from error
