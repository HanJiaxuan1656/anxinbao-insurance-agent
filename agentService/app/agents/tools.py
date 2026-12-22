import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from uuid import UUID
import json
import re
import time
import unicodedata
from typing import Annotated, Any, Literal
from weakref import WeakKeyDictionary
from langgraph.config import get_config, get_stream_writer
from langgraph.types import Command
from langchain_core.messages import ToolMessage
from fastapi.encoders import jsonable_encoder

from app.common.schemas import PaginationParams
from app.infra.database import AsyncSessionFactory
from app.modules.product.service import ProductService
from app.usecases.recommendation import CandidateRecommendationService
from langchain.tools import ToolRuntime, tool
from pydantic import Field, ValidationError
from app.agents.schemas import InsuranceAgentContext
from app.modules.claim.schemas import ClaimCreate
from app.modules.human_ticket.schemas import HandoffTicketDraft
from app.modules.insurance_plan.exceptions import (
    InsurancePlanNotDeletableError, InsurancePlanNotFoundError, InvalidPlanProductsError,
)
from app.modules.insurance_plan.schemas import (
    InsurancePlanDelete,
    InsurancePlanCreate,
    InsurancePlanRead,
)
from app.usecases.factories import (
    build_candidate_recommendation_service,
    build_claim_service,
    build_insurance_plan_service,
    build_policy_service,
    build_pricing_service,
    build_product_service,
)
from app.modules.pricing.catalog_cache import clear_catalog_cache
from app.modules.pricing.exceptions import (
    InvalidPricingParamsError,
    ProductNotQuotableError,
)
from app.modules.pricing.schemas import QuoteCreate
from app.modules.pricing.service import PricingService
from app.modules.product.schemas import CandidateCategories, CandidateLimit, InsuredAge, PremiumThreshold

ClauseTopK = Annotated[int, Field(ge=1, le=10)]
PositiveProductId = Annotated[int, Field(gt=0)]
ProductNameLimit = Annotated[int, Field(ge=1, le=10)]
ProductName = Annotated[str, Field(min_length=1, max_length=200)]

_PRODUCT_NAME_PUNCTUATION = re.compile(
    r"[\s()\[\]{}<>“”\"'·、,，.。:：;；!！?？\-_/\\|]+"
)
_PRODUCT_NAME_CACHE_TTL_SECONDS = 60.0
_DEFAULT_SESSION_FACTORY = AsyncSessionFactory
_DEFAULT_PRODUCT_SERVICE = ProductService
_BUILTIN_PRODUCT_SERVICE = ProductService
_DEFAULT_PRICING_SERVICE = PricingService
_DEFAULT_RECOMMENDATION_SERVICE = CandidateRecommendationService


def _resolve_product_service(session: Any) -> ProductService:
    if ProductService is _BUILTIN_PRODUCT_SERVICE:
        return build_product_service(session)
    return ProductService(session)


@dataclass(frozen=True)
class _ProductNameEntry:
    """名称解析缓存条目，脱离 ORM Session 生命周期保存轻量字段。"""

    id: int
    name: str
    clause_name: str
    insurer: str
    category: str
    status: str


_product_name_cache: tuple[float, tuple[_ProductNameEntry, ...]] | None = None
_product_name_cache_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()


def _get_product_cache_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _product_name_cache_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _product_name_cache_locks[loop] = lock
    return lock


def clear_product_name_cache() -> None:
    """清空产品名称解析的进程内缓存，便于产品变更或测试隔离。"""
    global _product_name_cache
    _product_name_cache = None
    clear_catalog_cache()


async def _load_active_products_for_resolution() -> list[Any]:
    """读取在售产品用于名称解析；未替换依赖时复用短 TTL 并发安全内存缓存。"""
    global _product_name_cache
    use_cache = (
        AsyncSessionFactory is _DEFAULT_SESSION_FACTORY
        and ProductService is _DEFAULT_PRODUCT_SERVICE
    )
    now = time.monotonic()
    if use_cache and _product_name_cache is not None:
        cached_at, cached_entries = _product_name_cache
        if now - cached_at < _PRODUCT_NAME_CACHE_TTL_SECONDS:
            return list(cached_entries)

    if not use_cache:
        async with AsyncSessionFactory() as session:
            products = await _resolve_product_service(session).list_products()
        return list(products)

    # 使用单飞异步锁防缓存击穿，过期瞬间只允许一个协程回源查库。
    async with _get_product_cache_lock():
        now = time.monotonic()
        if _product_name_cache is not None:
            cached_at, cached_entries = _product_name_cache
            if now - cached_at < _PRODUCT_NAME_CACHE_TTL_SECONDS:
                return list(cached_entries)

        async with AsyncSessionFactory() as session:
            products = await _resolve_product_service(session).list_products()

        entries = tuple(
            _ProductNameEntry(
                id=int(product.id),
                name=str(product.name),
                clause_name=str(product.clause_name),
                insurer=str(product.insurer),
                category=str(product.category),
                status=str(product.status),
            )
            for product in products
        )
        _product_name_cache = (time.monotonic(), entries)
        return list(entries)


def normalize_product_name(value: str) -> str:
    """把产品名归一化为无标点、无空白的半角小写串，用于简称匹配。"""
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return _PRODUCT_NAME_PUNCTUATION.sub("", normalized)


def _is_ordered_subsequence(needle: str, haystack: str) -> bool:
    """判断 needle 的字符能否按顺序在 haystack 中找到，允许中间插入其他字符。"""
    iterator = iter(haystack)
    return all(char in iterator for char in needle)


def _product_name_rank(needle: str, product: Any) -> tuple[int, str] | None:
    """返回产品与名称的匹配等级；不匹配返回 None。"""
    fields = (
        normalize_product_name(product.name),
        normalize_product_name(product.clause_name),
        normalize_product_name(product.insurer),
    )
    for rank, field in enumerate(fields[:3]):
        if needle in field:
            return rank, "exact"
    if len(needle) >= 4:
        for offset, field in enumerate(fields[:2]):
            if _is_ordered_subsequence(needle, field):
                return 3 + offset, "fuzzy"
    return None


def emit_additional_info(data: dict[str, Any]) -> None:
    """在 LangGraph 流式运行上下文内安全推送结构化附加信息。"""
    if not data:
        return
    try:
        writer = get_stream_writer()
    except (RuntimeError, KeyError):
        # 脱离 LangGraph Pregel 流上下文（如直接单测节点或 tool.ainvoke）时跳过推送
        return
    writer({"type": "additional_info", "data": data})


@tool
async def query_candidate_products(
    categories: CandidateCategories,
    premium_min: PremiumThreshold | None = None,
    limit_per_category: CandidateLimit = 5,
    insured_age: InsuredAge | None = None,
    gender: Literal["male", "female"] | None = None,
    social_security: Literal["yes", "no"] | None = None,
):
    """
    根据险种和保费条件查询可用于推荐的候选保险产品。当用户咨询具体保险产品或需要保险产品推荐时使用。

    Args:
        categories: 产品分类列表，可选值为 medical、critical_illness、life、accident。
        premium_min: 单款年缴预算上限（含），按画像及其余默认档位试算后筛选和排序。
        gender: 已知被保人性别时传入，male 或 female。
        social_security: 已知被保人社保情况时传入，yes 或 no。
        limit_per_category: 每个险种最多返回的产品数量，范围1至100，可选参数，默认5。
        insured_age: 被保人实际周岁（0 到 105），已知时必须传入，先筛选投保年龄再按价格取候选。
    """

    async with AsyncSessionFactory() as session:
        service = (
            build_candidate_recommendation_service(session)
            if CandidateRecommendationService is _DEFAULT_RECOMMENDATION_SERVICE
            else CandidateRecommendationService(session)
        )
        products = await service.list_candidates(
            categories,
            premium_min,
            limit_per_category,
            insured_age=insured_age,
            gender=gender,
            social_security=social_security,
        )
        return jsonable_encoder(products)


@tool
async def resolve_product_by_name(
    name: ProductName,
    limit: ProductNameLimit = 5,
) -> dict[str, Any]:
    """按产品名称、简称、保险公司或条款文件名反查产品编号与条款名。

    当用户用口语简称提到某个具体保险产品（例如"福满佳C款悦享版"）而尚未给出
    product_id 时调用本工具，再用返回的 product_id 调用 query_product_clause。
    本工具只做名称解析，不用于产品推荐，不替代 query_candidate_products。

    Args:
        name: 用户提到的产品名称、简称、保险公司或条款文件名片段。
        limit: 最多返回的候选数量，范围1至10，默认5。
    """
    needle = normalize_product_name(name)
    if not needle:
        return {"matched": 0, "products": [], "message": "产品名称为空，无法解析。"}

    products = await _load_active_products_for_resolution()

    scored: list[tuple[int, int, Any, str]] = []
    for product in products:
        rank = _product_name_rank(needle, product)
        if rank is not None:
            match_rank, match_type = rank
            scored.append((match_rank, product.id, product, match_type))
    scored.sort(key=lambda item: (item[0], item[1]))

    # 存在精确子串命中时，不再被有序子序列的模糊候选稀释成“多候选”
    exact_hits = [item for item in scored if item[3] == "exact"]
    effective_hits = exact_hits if exact_hits else scored

    if not effective_hits:
        message = "未匹配到在售产品，请核对名称或向用户确认保险公司与产品全称。"
    elif len(effective_hits) == 1 and effective_hits[0][3] == "exact":
        message = "已唯一匹配到产品，请用返回的 product_id 调用 query_product_clause。"
    else:
        message = "匹配到多个或非精确候选，请先与用户确认具体产品再调用 query_product_clause。"

    return {
        "matched": len(effective_hits),
        "products": [
            {
                "product_id": product.id,
                "name": product.name,
                "clause_name": product.clause_name,
                "insurer": product.insurer,
                "category": product.category,
                "status": product.status,
                "match_type": match_type,
            }
            for _, _, product, match_type in effective_hits[:limit]
        ],
        "message": message,
    }


@tool
async def get_product_pricing_schema(
    product_id: PositiveProductId,
) -> dict[str, Any]:
    """查询指定保险产品的动态保费试算参数定义、可选计划及字段取值范围。

    在为用户做精确保费试算前调用本工具，确认需要提供的参数键名（如 plan_code、insured.age 等）和合法选项。
    """
    async with AsyncSessionFactory() as session:
        service = (
            build_pricing_service(session)
            if PricingService is _DEFAULT_PRICING_SERVICE
            else PricingService(session)
        )
        try:
            schema = await service.get_pricing_schema(product_id)
        except ProductNotQuotableError as exc:
            return {"error": True, "code": exc.code, "message": exc.message}
    return jsonable_encoder(schema)


@tool
async def calculate_premium_quote(
    product_id: PositiveProductId,
    answers: dict[str, Any],
    runtime: ToolRuntime[InsuranceAgentContext],
) -> dict[str, Any]:
    """根据产品与用户条件实时计算年缴保费并生成试算单。

    Args:
        product_id: 保险产品 ID。
        answers: 按 get_product_pricing_schema 返回的 fields[*].key 填写的试算参数字典。
    """
    async with AsyncSessionFactory() as session:
        service = (
            build_pricing_service(session)
            if PricingService is _DEFAULT_PRICING_SERVICE
            else PricingService(session)
        )
        try:
            quote = await service.create_quote(
                user_id=runtime.context.user_id,
                data=QuoteCreate(product_id=product_id, answers=answers),
            )
        except (ProductNotQuotableError, InvalidPricingParamsError) as exc:
            return {"error": True, "code": exc.code, "message": exc.message}
    return jsonable_encoder(quote)

@tool
async def save_insurance_plan(
        plan: InsurancePlanCreate,
        runtime: ToolRuntime[InsuranceAgentContext],
) -> Command:
    """
    生成当前保险推荐方案的草稿，交由用户确认后再保存。
    当你查询完候选产品后，根据用户画像、候选产品生成保险组合方案，调用本工具提交草稿；
    本工具不会立即写库，父图会暂停并向用户展示确认卡片。
    """

    # 后续模型输出先由父图核对，再一次性发给前端，避免错误操作指令被逐字推送。
    if runtime.stream_writer:
        runtime.stream_writer({"type": "plan_draft_pending"})
    # 产品合法性由父图确认节点在展示确认卡前和落库时统一校验；此处生成新草稿并清空旧草稿标识。
    return Command(
        update={
            "pending_draft": {
                "kind": "plan",
                "payload": plan.model_dump(mode="json"),
                "draft_id": None,
            },
            "messages": [
                ToolMessage(
                    content="已生成待核对的方案草稿。按钮为“确认保存方案”，仅保存未投保方案，不下单、不扣款。",
                    tool_call_id=runtime.tool_call_id,
                )
            ],
        }
    )


@tool
async def save_handoff_draft(
    ticket: HandoffTicketDraft,
    runtime: ToolRuntime[InsuranceAgentContext],
) -> Command:
    """
    生成转人工服务工单草稿，交由用户确认后再正式创建工单。
    必须在明确获知联系人姓名（contact_name）、联系电话（contact_phone）及具体问题（reason）后调用；
    reason 须以用户第一人称口吻描述其诉求，禁止写成「用户反映…」「该客户…」等第三人称转述。
    严禁编造或猜测姓名与电话占位符。本工具不会立即建单，父图会暂停并展示工单确认卡片。
    """
    return Command(
        update={
            "pending_draft": {
                "kind": "handoff",
                "payload": ticket.model_dump(mode="json"),
                "draft_id": None,
            },
            "messages": [
                ToolMessage(
                    content="人工服务工单草稿已生成，等待用户确认提交。",
                    tool_call_id=runtime.tool_call_id,
                )
            ],
        }
    )


@tool
async def list_my_policies(
    runtime: ToolRuntime[InsuranceAgentContext],
    page: Annotated[int, Field(ge=1, le=100000)] = 1,
    policy_id: UUID | None = None,
) -> dict[str, Any]:
    """按页查询本人保单，每页 10 条。has_more 为真时可翻页，指定 policy_id 可查单条。"""
    async with AsyncSessionFactory() as session:
        service = build_policy_service(session)
        if policy_id:
            policies = [await service.get_policy(runtime.context.user_id, policy_id)]
            more = False
        else:
            result = await service.list_policies_paged(runtime.context.user_id, PaginationParams(page=page, page_size=10))
            policies = result.items
            more = page < result.total_pages

    return jsonable_encoder({"page": page, "has_more": more, "items": [
            {
                "id": str(policy.id),
                "policy_number": policy.policy_number,
                "product_id": policy.product_id,
                "product_name": policy.product_name,
                "category": policy.category,
                "insurer": policy.insurer,
                "status": policy.status,
                "claimable": policy.status == "active",
                "requires_incident_time": policy.status == "expired" and policy.expires_at is not None,
                "effective_at": policy.effective_at,
                "expires_at": policy.expires_at,
                "coverage_amount": policy.coverage_amount,
                "premium_amount": policy.premium_amount,
            }
            for policy in policies
        ]})


@tool
async def list_my_claims(
    runtime: ToolRuntime[InsuranceAgentContext],
    page: Annotated[int, Field(ge=1, le=100000)] = 1,
    claim_id: UUID | None = None,
) -> dict[str, Any]:
    """每页查询本人 10 条理赔摘要。has_more 表示可翻页，传 claim_id 获取说明和审核备注。"""
    async with AsyncSessionFactory() as session:
        service = build_claim_service(session)
        if claim_id:
            claim = await service.get_claim(runtime.context.user_id, claim_id)
            return jsonable_encoder({"items": [claim], "has_more": False})
        result = await service.list_claims_paged(runtime.context.user_id, PaginationParams(page=page, page_size=10))
        return {"items": [c.model_dump(mode="json", exclude={"description", "review_note"})
                          for c in result.items],
                "page": page, "has_more": page < result.total_pages}


@tool
async def save_claim_draft(
    claim: ClaimCreate,
    runtime: ToolRuntime[InsuranceAgentContext],
) -> Command:
    """
    生成自助理赔申请草稿，交由用户确认后再正式提交审核。
    必须先核实目标保单 policy_id 与出险说明 description。已到期保单仅支持补报保障期内事故，须由用户明确提供含时区的出险时间 incident_at；
    policy_id 必须是 list_my_policies 返回的 UUID 格式 id，严禁传入 POL-... 开头的保单号；
    严禁编造保单编号或猜测申请金额（未明确金额时请保留为空）。本工具不会立即建单，父图会暂停并展示理赔确认卡片。
    """
    return Command(
        update={
            "pending_draft": {
                "kind": "claim",
                "payload": claim.model_dump(mode="json"),
                "draft_id": None,
            },
            "messages": [
                ToolMessage(
                    content="理赔申请草稿已生成，等待用户确认提交。",
                    tool_call_id=runtime.tool_call_id,
                )
            ],
        }
    )


@tool
async def find_insurance_plan(
        runtime: ToolRuntime[InsuranceAgentContext],
):
    """
    查询已经保存到数据库的当前用户的保险推荐方案。
    """

    async with AsyncSessionFactory() as session:
        service = build_insurance_plan_service(session)
        plans: list[InsurancePlanRead] = await service.find_plan(
            user_id=runtime.context.user_id
        )

    return jsonable_encoder(plans)


@tool
async def find_personal_profile(
        runtime: ToolRuntime[InsuranceAgentContext],
) -> dict[str, Any]:
    """查询当前用户已保存的个人画像，判断是否已有画像后再追问信息。

    返回has_profile及各保险方案的非空画像快照，包含方案来源和时间。
    多个快照分别返回，不能擅自合并为同一个人的最新画像。
    只读取已保存的方案画像，不从聊天记录推断，也不查询其他用户。
    """
    async with AsyncSessionFactory() as session:
        service = build_insurance_plan_service(session)
        result = await service.find_personal_profile(
            user_id=runtime.context.user_id
        )

    return jsonable_encoder(result)


async def _prepare_plan_change(
    request: InsurancePlanDelete, runtime: ToolRuntime[InsuranceAgentContext],
    replacement: InsurancePlanCreate | None = None,
) -> Command:
    if runtime.stream_writer:
        runtime.stream_writer({"type": "plan_draft_pending"})
    change = None
    try:
        async with AsyncSessionFactory() as session:
            change = await build_insurance_plan_service(session).prepare_change(
                runtime.context.user_id, request, replacement
            )
        text = "变更草稿已生成，等待用户确认，尚未修改或删除任何方案。"
    except (InsurancePlanNotDeletableError, InsurancePlanNotFoundError):
        text = "没有可操作的未投保方案，请核对方案编号和投保状态。"
    except InvalidPlanProductsError as exc:
        text = f"新方案未通过校验，原方案保留。{exc}"
    return Command(
        update={
            "pending_draft": (
                {"kind": "plan_change", "payload": change.model_dump(mode="json"), "draft_id": None}
                if change
                else None
            ),
            "messages": [ToolMessage(content=text, tool_call_id=runtime.tool_call_id)],
        }
    )


@tool
async def delete_insurance_plan(
    request: InsurancePlanDelete, runtime: ToolRuntime[InsuranceAgentContext],
) -> Command:
    """仅准备删除确认卡，不直接删除。明确要求全部删除才可传 all_plans=true，否则指定 plan_id。"""
    return await _prepare_plan_change(request, runtime)


@tool
async def update_insurance_plan(
    plan_id: UUID, replacement: InsurancePlanCreate, runtime: ToolRuntime[InsuranceAgentContext],
) -> Command:
    """修改已有未投保方案或画像。先查询原方案，提交真实编号和保留未改字段的完整新方案，等待确认。"""
    return await _prepare_plan_change(InsurancePlanDelete(plan_id=plan_id), runtime, replacement)


# MinerU 解析 PDF 时把脚注编号转成 <sup>N</sup>，前端轻量 Markdown
# 渲染器不解析 HTML，会原样显示标签；在返回前转成可读的脚注文本。
_SUP_TAG_PATTERN = re.compile(r"<\s*sup\s*>\s*(\d+)\s*<\s*/\s*sup\s*>", re.IGNORECASE)


class ClauseRefCounter:
    """为同一轮对话内的多次条款检索分配连续、不冲突的编号起点。"""

    def __init__(self, start: int = 1) -> None:
        self._next = start

    def allocate(self, count: int) -> int:
        if count <= 0:
            return self._next
        start = self._next
        self._next += count
        return start


_clause_ref_counter: ContextVar[ClauseRefCounter | None] = ContextVar(
    "clause_ref_counter",
    default=None,
)


@contextmanager
def clause_ref_scope() -> Iterator[ClauseRefCounter]:
    """在脱离 LangGraph 配置的调用/测试中，为多次条款检索绑定共享编号作用域。"""
    existing = _clause_ref_counter.get()
    if existing is not None:
        yield existing
        return
    counter = ClauseRefCounter()
    token = _clause_ref_counter.set(counter)
    try:
        yield counter
    finally:
        _clause_ref_counter.reset(token)


def _allocate_clause_ref_start(count: int) -> int:
    try:
        configurable = get_config().get("configurable", {})
    except RuntimeError:
        configurable = {}
    counter = configurable.get("clause_ref_counter")
    if isinstance(counter, ClauseRefCounter):
        return counter.allocate(count)

    scoped = _clause_ref_counter.get()
    if scoped is not None:
        return scoped.allocate(count)

    return 1


def _normalize_clause_content(content: str) -> str:
    """把条款文本里的脚注 HTML 标签转成「（注N）」。"""
    return _SUP_TAG_PATTERN.sub(r"（注\1）", content)


@tool
async def query_product_clause(
        query: str,
        product_id: int,
        k: ClauseTopK = 5,
) -> str:
    """查询指定保险产品的条款内容。

    Args:
        query: 需要从保险条款中查询的问题。
        product_id: 保险产品ID。
        k: 返回最相关的条款父块数量，范围1至10，默认5。
    """
    from app.rag import retriever

    from app.agents.evidence import UNAVAILABLE, NO_MATCH
    from app.core.capabilities import capabilities

    if capabilities.retrieval is False:
        return UNAVAILABLE
    try:
        async with asyncio.timeout(15):
            chunks = await retriever.retrieve(query, k, product_id)
    except Exception as exc:
        from app.core.logging import get_logger
        get_logger(__name__).warning("条款检索异常", kind=type(exc).__name__, product_id=product_id)
        return UNAVAILABLE
    if not chunks:
        return NO_MATCH

    start = _allocate_clause_ref_start(len(chunks))
    # 把model转换字典数据
    sources = {
        # 给文档编号，最终格式 {"ref-001": {"content": ""}}
        f"ref-{i:03d}": {
            "product_id": chunk.product_id,
            "clause_name": chunk.clause_name,
            "section_path": chunk.section_path,
            "content": _normalize_clause_content(chunk.content),
        }
        for i, chunk in enumerate(chunks, start=start)
    }

    # 把sources写到自定义事件中
    emit_additional_info(sources)

    # 以JSON格式返回
    return json.dumps(sources, ensure_ascii=False)


def _validation_error_message(error: ValidationError) -> str:
    details = "；".join(
        f"{'.'.join(map(str, item['loc'])) or '参数'}：{item['msg']}"
        for item in error.errors()
    )
    return f"工具参数无效，请修正后重试：{details}"


for _tool in (
    query_candidate_products, resolve_product_by_name,
    get_product_pricing_schema, calculate_premium_quote,
    save_insurance_plan, save_handoff_draft, save_claim_draft,
    list_my_policies, list_my_claims,
    find_insurance_plan, find_personal_profile,
    delete_insurance_plan, update_insurance_plan, query_product_clause,
):
    _tool.handle_validation_error = _validation_error_message

save_insurance_plan.handle_tool_error = True
save_handoff_draft.handle_tool_error = True
save_claim_draft.handle_tool_error = True
