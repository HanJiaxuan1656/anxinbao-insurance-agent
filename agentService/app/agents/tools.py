import asyncio
import json
from typing import Annotated, Any
from uuid import uuid4
from langgraph.config import get_stream_writer
from langgraph.types import Command
from langchain_core.messages import ToolMessage
from langchain_core.tools import ToolException
from fastapi.encoders import jsonable_encoder

from app.infra.database import AsyncSessionFactory
from app.modules.product.models import Product
from app.modules.product.service import ProductService
from langchain.tools import ToolRuntime, tool
from pydantic import Field, ValidationError
from app.agents.schemas import HandoffDraftRequest, InsuranceAgentContext
from app.modules.insurance_plan.schemas import (
    InsurancePlanDelete,
    InsurancePlanCreate,
    InsurancePlanRead,
)
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.insurance_plan.exceptions import InvalidPlanProductsError
from app.modules.product.schemas import CandidateCategories, CandidateLimit, PremiumThreshold
from app.agents.evidence import source_snapshot, require_original_source

ClauseTopK = Annotated[int, Field(ge=1, le=10)]


@tool
async def prepare_handoff_ticket(
    request: HandoffDraftRequest,
    runtime: ToolRuntime[InsuranceAgentContext],
) -> Command:
    """收集转人工原因和用户自愿提供的联系方式后生成工单草稿，等待用户确认。

    只收集用户提供的事实，不编造联系资料；本工具不创建正式工单或安排人工接入。
    """
    request = HandoffDraftRequest.model_validate(request)
    draft = request.model_dump(mode="json")
    draft["_draft_id"] = uuid4().hex
    return Command(update={
        "pending_handoff": draft,
        "messages": [ToolMessage(
            content="人工服务工单草稿已生成，请等待用户确认；尚未提交正式工单。",
            tool_call_id=runtime.tool_call_id,
        )],
    })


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


def flatten_plan_items(plans: list[InsurancePlanRead]) -> list[dict[str, Any]]:
    """将方案列表展平为前端方案卡片所需的结构化明细列表。"""
    items: list[dict[str, Any]] = []
    for plan in plans:
        for item in plan.items:
            items.append({
                **item.model_dump(mode="json"),
                "plan_id": str(plan.id),
                "plan_name": plan.plan_name,
            })
    return items

@tool
async def query_candidate_products(
    categories: CandidateCategories,
    premium_min: PremiumThreshold | None = None,
    limit_per_category: CandidateLimit = 5
):
    """
    根据险种和保费条件查询可用于推荐的候选保险产品。当用户咨询具体保险产品或需要保险产品推荐时使用。

    Args:
        categories: 产品分类列表，可选值为 medical、critical_illness、life、accident。
        premium_min: 最低保费上限，可选参数，只返回最低保费小于该值的产品。
        limit_per_category: 每个险种最多返回的产品数量，范围1至100，可选参数，默认5。
    """

    async with AsyncSessionFactory() as session:
        # 1.初始化Service
        service = ProductService(session)
        # 2.调用Service，得到候选产品
        products: list[Product] = await service.list_candidates(
            categories,
            premium_min,
            limit_per_category
        )
        # 3.返回给AI并向前端推送候选产品卡片数据
        encoded = jsonable_encoder(products)
        if encoded:
            emit_additional_info({"candidate_products": encoded})
        return encoded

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

    # 确认卡片只能展示按产品 ID 查到的权威名称和险种，不能信任模型自行配对。
    try:
        async with AsyncSessionFactory() as session:
            plan = await InsurancePlanService(session).prepare_draft(plan)
    except InvalidPlanProductsError as error:
        raise ToolException(str(error)) from error

    draft = plan.model_dump(mode="json")
    # 身份在模型参数校验完成后由服务端生成，模型不能指定或复用它。
    draft["_draft_id"] = uuid4().hex
    return Command(
        update={
            "pending_plan": draft,
            "messages": [
                ToolMessage(
                    content="方案草稿已生成，已提交用户确认，等待确认结果。",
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
        service = InsurancePlanService(session)
        plans: list[InsurancePlanRead] = await service.find_plan(
            user_id=runtime.context.user_id
        )

    plan_items = flatten_plan_items(plans)
    if plan_items:
        emit_additional_info({"plan_items": plan_items})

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
        service = InsurancePlanService(session)
        result = await service.find_personal_profile(
            user_id=runtime.context.user_id
        )

    return jsonable_encoder(result)


@tool
async def delete_insurance_plan(
        request: InsurancePlanDelete,
        runtime: ToolRuntime[InsuranceAgentContext],
) -> dict[str, Any]:
    """按用户明确要求，删除其已保存的保险推荐方案及关联明细。

    Args:
        request: 指定plan_id，或在用户明确要求删除全部方案时设置all_plans=true。
            不能用于单独清空画像，不清除聊天历史或正式保单。
    """
    async with AsyncSessionFactory() as session:
        service = InsurancePlanService(session)
        result = await service.delete_plan(
            user_id=runtime.context.user_id, data=request
        )

    message = (
        f"已删除{result.affected_count}个保险方案及关联明细"
        if result.affected_count
        else "未找到需要删除的保险方案，可能已删除"
    )
    return {**jsonable_encoder(result), "message": message}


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
    from app.agents.source_reuse import archived_pdf_path

    chunks = await retriever.retrieve(query, k, product_id)
    if not chunks:
        return "没有查询到相关保险条款。"

    # 每次检索独立命名，防止同一轮多产品查询覆盖前一次的引用。
    # UUID 使用十进制表示，继续兼容前端 ref-纯数字 的引用解析。
    reference_prefix = uuid4().int
    # 把model转换字典数据
    sources = {}
    for i, chunk in enumerate(chunks, start=1):
        try:
            snapshot = require_original_source(source_snapshot(chunk))
        except (ValueError, TypeError):
            # Legacy/corrupt sources must not become normal citation events
            # before the researcher gets a chance to validate them.
            continue
        sources[f"ref-{reference_prefix}{i:03d}"] = snapshot
    # Ordinary clause questions may never enter plan confirmation. Check the
    # original archive here as well, before either the model or UI sees a ref.
    available_hashes = set()
    for digest in dict.fromkeys(source["source_sha256"] for source in sources.values()):
        try:
            await asyncio.to_thread(archived_pdf_path, digest)
        except (OSError, ValueError):
            continue
        available_hashes.add(digest)
    sources = {reference: source for reference, source in sources.items()
               if source["source_sha256"] in available_hashes}
    if not sources:
        return "没有查询到具有已核验 PDF 原文定位的相关保险条款，请重新导入条款。"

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
    query_candidate_products, save_insurance_plan, find_insurance_plan, find_personal_profile,
    delete_insurance_plan, query_product_clause, prepare_handoff_ticket,
):
    _tool.handle_validation_error = _validation_error_message

save_insurance_plan.handle_tool_error = True
