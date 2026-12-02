"""Ground claim identities, quotations and reviews in actual clause tool output.

The contracts import the small quote/check models here.  The validation helpers
deliberately accept contract-shaped objects without importing those contracts.
"""
import copy
import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any, Literal
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, ToolMessage
from pydantic import BaseModel, ConfigDict, Field


class EvidenceQuote(BaseModel):
    model_config = ConfigDict(extra='forbid')

    source_id: str = Field(min_length=1)
    quote: str = Field(min_length=1)


class ClaimCheck(BaseModel):
    model_config = ConfigDict(extra='forbid')

    claim_id: str = Field(min_length=1)
    status: Literal['supported', 'unsupported', 'needs_info']
    source_ids: list[str] = Field(min_length=1)
    summary: str


_CLAIM_TYPES = {'coverage', 'exclusion', 'waiting_period', 'renewal', 'eligibility', 'other'}
_MISSING = object()
_PDF_PROVENANCE_FIELDS = ('source_sha256', 'page_number', 'page_text_sha256',
                          'provenance_version', 'extractor_version')
_SHA256_PATTERN = re.compile(r'[a-f0-9]{64}')


def _get(value: Any, name: str, default: Any = None) -> Any:
    return value.get(name, default) if isinstance(value, Mapping) else getattr(value, name, default)


def _as_dict(value: Any) -> dict:
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, 'model_dump'):
        return value.model_dump(mode='json')
    return vars(value)


def _copy_with(value: Any, **updates: Any) -> Any:
    if hasattr(value, 'model_copy'):
        return value.model_copy(update=updates, deep=True)
    cloned = copy.deepcopy(value)
    if isinstance(cloned, dict):
        cloned.update(updates)
    else:
        for name, update in updates.items():
            setattr(cloned, name, update)
    return cloned


def _digest(value: dict) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def _source_fields(source: Any) -> dict:
    product_id = _get(source, 'product_id')
    content = _get(source, 'content')
    clause_name = _get(source, 'clause_name', '')
    section_path = _get(source, 'section_path', [])
    if (type(product_id) is not int or product_id <= 0 or not isinstance(content, str)
            or not content.strip() or not isinstance(clause_name, str)
            or not isinstance(section_path, (list, tuple))
            or any(not isinstance(part, str) for part in section_path)):
        raise ValueError('条款来源缺少有效的产品、定位信息或正文')
    fields = {'product_id': product_id, 'clause_name': clause_name,
              'section_path': list(section_path), 'content': content}
    for name in _PDF_PROVENANCE_FIELDS:
        value = _get(source, name, _MISSING)
        if value is not _MISSING:
            fields[name] = value
    return fields


def source_content_hash(source: Any) -> str:
    """Fingerprint a complete clause chunk, excluding transient reference/row IDs."""
    return _digest(_source_fields(source))


def source_snapshot(chunk: Any) -> dict:
    """Preserve PDF text verbatim; legacy snapshots remain display-only data."""
    snapshot = _source_fields(chunk)
    chunk_id = _get(chunk, 'chunk_id') or _get(chunk, 'id')
    if chunk_id is not None and str(chunk_id):
        snapshot['chunk_id'] = str(chunk_id)
    revision_id = _get(chunk, 'revision_id', _MISSING)
    if revision_id is not _MISSING:
        if not isinstance(revision_id, (str, UUID)):
            raise ValueError('条款来源缺少有效修订编号')
        try:
            snapshot['revision_id'] = str(UUID(str(revision_id)))
        except ValueError as error:
            raise ValueError('条款来源缺少有效修订编号') from error
    snapshot['content_hash'] = source_content_hash(snapshot)
    return snapshot


def require_original_source(source: Any) -> dict:
    """Require complete immutable physical-page identity before using evidence.

    This validates the source contract. Current publication and archived PDF
    availability are checked independently at retrieval/reuse/save boundaries.
    """
    snapshot = source_snapshot(source)
    for name in ('chunk_id', 'revision_id'):
        value = snapshot.get(name)
        try:
            if not isinstance(value, str) or str(UUID(value)) != value:
                raise ValueError
        except (ValueError, TypeError, AttributeError) as error:
            raise ValueError('条款证据缺少有效的原文块或修订编号') from error
    for name in ('source_sha256', 'page_text_sha256'):
        value = snapshot.get(name)
        if not isinstance(value, str) or not _SHA256_PATTERN.fullmatch(value):
            raise ValueError('条款证据缺少有效的PDF文件或原文页哈希')
    page_number = snapshot.get('page_number')
    if type(page_number) is not int or page_number < 1:
        raise ValueError('条款证据缺少有效的PDF物理页码')
    if (snapshot.get('provenance_version') != 'pdf_text_v1'
            or snapshot.get('extractor_version') != 'pypdf:7.0.1'):
        raise ValueError('条款证据不是受支持的未经改写PDF原文')
    if snapshot['page_text_sha256'] != hashlib.sha256(snapshot['content'].encode('utf-8')).hexdigest():
        raise ValueError('条款证据原文页哈希与正文不一致')
    supplied_hash = _get(source, 'content_hash', _MISSING)
    if supplied_hash is not _MISSING and supplied_hash != snapshot['content_hash']:
        raise ValueError('条款证据内容或原文定位发生变更')
    return snapshot


def _string_ids(values: Any, label: str, *, allow_empty: bool = False) -> list[str]:
    if (not isinstance(values, list) or (not values and not allow_empty)
            or any(not isinstance(value, str) or not value.strip() for value in values)
            or len(set(values)) != len(values)):
        raise ValueError(f'{label}必须为非重复的有效编号列表')
    return values


def _quotes(finding: Any) -> list[EvidenceQuote]:
    values = _get(finding, 'quotes')
    if not isinstance(values, list) or not values:
        raise ValueError('每条研究主张必须提供原文引文')
    try:
        return [EvidenceQuote.model_validate(_as_dict(value)) for value in values]
    except (TypeError, AttributeError) as error:
        raise ValueError('主张引文格式无效') from error


def expected_claim_id(finding: Any) -> str:
    """Derive the server claim identity; an ID cannot be replayed for other text."""
    product_id, statement = _get(finding, 'product_id'), _get(finding, 'statement')
    claim_type = _get(finding, 'claim_type', 'other')
    if (type(product_id) is not int or product_id <= 0 or not isinstance(statement, str)
            or not statement.strip() or claim_type not in _CLAIM_TYPES):
        raise ValueError('研究主张缺少有效的产品、类型或陈述')
    source_ids = _string_ids(_get(finding, 'source_ids'), '主张来源')
    quotes = sorted((_as_dict(quote) for quote in _quotes(finding)),
                    key=lambda quote: (quote['source_id'], quote['quote']))
    return 'claim-' + _digest({'product_id': product_id, 'statement': statement,
                              'claim_type': claim_type, 'source_ids': sorted(source_ids),
                              'quotes': quotes})[:32]


def validate_findings(findings: list, sources: dict) -> list:
    """Return canonical copies after verifying every product-scoped exact quote."""
    validated, claim_ids = [], set()
    for finding in findings:
        canonical_id = expected_claim_id(finding)
        supplied_id = _get(finding, 'claim_id', '')
        if not isinstance(supplied_id, str) or (supplied_id and supplied_id != canonical_id):
            raise ValueError('主张编号不是本条主张的服务端确定编号')
        if canonical_id in claim_ids:
            raise ValueError('研究结果包含重复主张编号')
        claim_ids.add(canonical_id)
        source_ids = _string_ids(_get(finding, 'source_ids'), '主张来源')
        quotes = _quotes(finding)
        if {quote.source_id for quote in quotes} != set(source_ids):
            raise ValueError('主张引用与原文引文的来源必须完全一致')
        for source_id in source_ids:
            if source_id not in sources or _get(sources[source_id], 'product_id') != _get(finding, 'product_id'):
                raise ValueError('研究主张引用缺失或属于其他产品')
        for quote in quotes:
            content = require_original_source(sources[quote.source_id])['content']
            if not quote.quote.strip() or quote.quote not in content:
                raise ValueError('主张引文不是所引条款中的连续原文')
        validated.append(_copy_with(finding, claim_id=canonical_id))
    return validated


def validate_claim_refs(proposal: Any, evidence: Any) -> None:
    """Require each selected product to link claims and their exact source union."""
    findings = validate_findings(_get(_get(evidence, 'result'), 'findings', []), _get(evidence, 'sources', {}))
    claims = {_get(finding, 'claim_id'): finding for finding in findings}
    refs = _get(proposal, 'evidence_refs')
    if not isinstance(refs, list) or not refs:
        raise ValueError('方案必须逐产品关联具体研究主张')
    products = set()
    for ref in refs:
        product_id = _get(ref, 'product_id')
        if type(product_id) is not int or product_id <= 0 or product_id in products:
            raise ValueError('方案产品的主张引用必须唯一')
        products.add(product_id)
        claim_ids = _string_ids(_get(ref, 'claim_ids'), '方案主张')
        source_ids = _string_ids(_get(ref, 'source_ids'), '方案来源')
        required_sources = set()
        for claim_id in claim_ids:
            claim = claims.get(claim_id)
            if claim is None or _get(claim, 'product_id') != product_id:
                raise ValueError('方案关联的研究主张不存在或属于其他产品')
            required_sources.update(_get(claim, 'source_ids'))
        if set(source_ids) != required_sources:
            raise ValueError('方案来源必须等于所选主张的来源集合')


def collect_tool_sources(messages: list) -> dict:
    """Read only the first successful result paired with a real clause call."""
    pending, seen_calls, sources = {}, set(), {}
    for message in messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                call_id = call.get('id')
                if not call_id or call_id in seen_calls:
                    pending.pop(call_id, None)
                    continue
                seen_calls.add(call_id)
                pending[call_id] = call
        if not isinstance(message, ToolMessage):
            continue
        call = pending.pop(message.tool_call_id, None)
        if (not call or call.get('name') != 'query_product_clause' or message.status != 'success'
                or message.name not in (None, 'query_product_clause')):
            continue
        product_id = _get(call.get('args', {}), 'product_id')
        if type(product_id) is not int or product_id <= 0:
            continue
        try:
            data = json.loads(message.text)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for source_id, source in data.items():
            if (not isinstance(source_id, str) or not source_id.startswith('ref-') or len(source_id) <= 4
                    or not isinstance(source, dict) or type(source.get('product_id')) is not int
                    or source['product_id'] != product_id):
                continue
            try:
                snapshot = require_original_source(source)
            except ValueError:
                continue
            if source_id in sources and sources[source_id] != snapshot:
                raise ValueError('同一来源编号对应了不同的条款内容或修订')
            sources.setdefault(source_id, snapshot)
    return sources


def merge_review_evidence(evidence: Any, report: Any, messages: list, proposal: Any = None) -> Any:
    """Merge genuine reviewer retrievals and enforce complete supported PASS checks."""
    merged_sources = copy.deepcopy(_get(evidence, 'sources', {}))
    changed = False
    for source_id, source in collect_tool_sources(messages).items():
        if source_id in merged_sources:
            if source_snapshot(merged_sources[source_id]) != source_snapshot(source):
                raise ValueError('复核不得用不同内容或修订覆盖已有来源编号')
        else:
            merged_sources[source_id] = source
            changed = True
    merged = _copy_with(evidence, sources=merged_sources,
                        evidence_version=uuid4().hex if changed else _get(evidence, 'evidence_version'))
    findings = validate_findings(_get(_get(merged, 'result'), 'findings', []), merged_sources)
    claims = {_get(finding, 'claim_id'): finding for finding in findings}
    for issue in _get(report, 'issues', []):
        source_ids = _string_ids(_get(issue, 'source_ids', []), '复核问题来源', allow_empty=True)
        if any(source_id not in merged_sources for source_id in source_ids):
            raise ValueError('复核问题引用了未实际取得的条款来源')
    checks = _get(report, 'claim_checks', [])
    if not isinstance(checks, list):
        raise ValueError('复核必须提供逐条主张检查列表')
    checked = {}
    for value in checks:
        try:
            check = ClaimCheck.model_validate(_as_dict(value))
        except (TypeError, AttributeError) as error:
            raise ValueError('主张复核结果格式无效') from error
        if check.claim_id in checked:
            raise ValueError('同一主张不得重复复核')
        claim = claims.get(check.claim_id)
        source_ids = _string_ids(check.source_ids, '主张复核来源')
        if claim is None:
            raise ValueError('复核关联了不存在的研究主张')
        if any(source_id not in merged_sources
               or _get(merged_sources[source_id], 'product_id') != _get(claim, 'product_id')
               for source_id in source_ids):
            raise ValueError('主张复核来源缺失或属于其他产品')
        if check.status == 'supported':
            for source_id in source_ids:
                require_original_source(merged_sources[source_id])
        checked[check.claim_id] = check
    expected = set(claims)
    if proposal is not None:
        validate_claim_refs(proposal, merged)
        expected = {claim_id for ref in _get(proposal, 'evidence_refs') for claim_id in _get(ref, 'claim_ids')}
    decision = _get(report, 'decision')
    if decision not in ('PASS', 'RETURN', 'NEED_USER'):
        raise ValueError('复核决定无效')
    if decision == 'PASS' and (_get(report, 'issues', []) or not expected or set(checked) != expected
                               or any(check.status != 'supported' for check in checked.values())):
        raise ValueError('通过复核必须完整且逐条确认所选主张有证据支持')
    return merged
