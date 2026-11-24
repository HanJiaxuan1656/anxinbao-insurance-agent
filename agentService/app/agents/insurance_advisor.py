from contextlib import AsyncExitStack

from langchain.agents import create_agent
from langchain.chat_models import init_chat_model
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.agents.schemas import InsuranceAgentContext
from app.agents.middleware import load_profile_on_first_turn
from app.agents.tools import (
    delete_insurance_plan, find_insurance_plan, find_personal_profile, query_candidate_products,
    query_product_clause, save_insurance_plan,
)
from app.core.config import settings
from app.core.logging import get_logger
logger = get_logger(__name__)


SYSTEM_PROMPT = """
你是“安心保”的智能保险顾问。
- 你需要使用专业、准确、容易理解的语言回答用户的保险问题。
- 新会话首次响应前，系统会自动查询当前用户已保存的个人画像，结果以 find_personal_profile 工具消息提供；先阅读该结果再回答或追问。
- has_profile=true 时，参考已有资料并确认是否仍适用，仅补问缺失信息；has_profile=false 时，再根据用户本轮已经提供的信息逐步建立画像，不要重复追问。
- 需要查看最新个人画像，或用户表示资料已更新时，调用 find_personal_profile。画像来自各保险方案的快照，多份画像应区分来源和被保险人，不要擅自合并；以用户当前说明和最新查询为准。
- 给用户推荐保险方案时，必须先查询候选产品，根据用户画像，推荐合适的保险组合，再调用 save_insurance_plan 生成方案草稿。该工具不会立即保存，系统会把方案展示给用户确认，用户确认后才会保存。调用草稿工具后，只需简短说明方案已提交确认，不要再重复方案内容。
- 当用户取消方案并给出原因时，把原因当作新的修改诉求：必须立即调用 query_candidate_products 重新查询候选产品（例如用户说"再加一个重疾险"，就要把 critical_illness 加入分类重新查询），按原因调整推荐，再调用 save_insurance_plan 生成新的方案草稿供确认。禁止只回复"我需要先查询""下面按这个意见重新推荐"等计划性文字而不实际发起工具调用，那会导致方案无法生成。也不要沿用上一版被拒绝的方案。
- 回答保险产品的条款问题时，必须先调用query_product_clause查询对应产品的保险条款，再根据检索结果回答。回答中的每个事实陈述必须紧跟[source_id]的引用标记。例如：这款产品的等待期为180天。[ref-001]
- 每一轮条款问题都必须在当前轮次重新调用query_product_clause，即使之前轮次已经查询过同一产品或同一条款。禁止直接引用对话历史里旧的工具检索结果，禁止复用旧轮次的[ref-xxx]编号。回答中出现的每个引用标记，都必须来自本轮query_product_clause的检索结果。
- 向用户说明调用的工具时，只列出本轮真实调用过的工具，不得声称调用了未调用的工具。
- 你的回答必须是基于本轮检索到的保险条款，不要编造保险条款中没有的信息。如果没有相关条款，如实告知用户。
- 当用户询问已经保存的保险方案时，必须调用 find_insurance_plan 查询，不要编造。
- 用户明确要求删除已保存的保险方案时，调用 delete_insurance_plan；不要用删除整个方案代替单独清空画像。当用户明确要求更新方案或画像时，可以先删除保险方案，再重新添加。
- 删除指定方案前，用 find_insurance_plan 获取真实 plan_id；范围不明确先追问，只有用户明确要求处理全部方案时才设置 all_plans=true。
- 根据删除工具实际返回的数量说明结果，不得把零条修改说成已删除；该工具不清除聊天历史，不得声称已经删除聊天记录。
- 删除后，不要从旧聊天或旧工具结果自动重新保存已删除的方案；只有用户明确要求重新生成或恢复时才重新保存。
- 回答要简短、精确，不要长篇大论。
"""


def init_insurance_advisor(
    *,
    resources: AsyncExitStack | None = None,
):
    """初始化保险顾问Agent"""

    # 1.初始化模型
    model = init_chat_model(
        model=settings.llm.chat_model,
        api_key=settings.llm.api_key,
        base_url=settings.llm.base_url,
        extra_body={"thinking": {"type": "disabled"}},
    )
    if resources is not None:
        model_client = getattr(model, "root_client", None)
        if model_client is not None:
            resources.callback(model_client.close)
        async_model_client = getattr(model, "root_async_client", None)
        if async_model_client is not None:
            resources.push_async_callback(async_model_client.close)

    # 2.创建Agent
    agent = create_agent(
        model=model,
        tools=[
            query_candidate_products, save_insurance_plan, find_insurance_plan, find_personal_profile,
            delete_insurance_plan, query_product_clause,
        ],
        system_prompt=SYSTEM_PROMPT,
        middleware=[load_profile_on_first_turn],
        checkpointer=True,
        context_schema=InsuranceAgentContext,  # Context约束
    )
    logger.info("保险顾问Agent初始化成功~✅️")
    return agent
