"""用同一目录、条款和模型回答比较普通 ReAct 与显式条款短链路。"""

from contextlib import asynccontextmanager
import re
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents import insurance_advisor
from app.agents.dependencies import agent_deps_scope
from app.agents.evidence import capabilities, NO_MATCH, UNAVAILABLE
from app.agents.schemas import InsuranceAgentContext
from app.core.config import settings
from scripts import eval_e2e


PRODUCT = SimpleNamespace(id=16, name="安心百万医疗险2026（家庭版）", insurer="安和财险",
                          clause_name="家庭版条款.md", category="medical", status="active")
QUESTION = "安心百万医疗险2026家庭版一般住院保障额度和重大疾病医疗额度分别是多少？"


@asynccontextmanager
async def _session():
    yield None


class ScriptedModel:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.inputs = []
        self.bindings = []

    def bind_tools(self, tools, **kwargs):
        self.bindings.append(tools)
        return self

    async def ainvoke(self, messages, **kwargs):
        self.inputs.append(messages)
        return next(self.responses)


class ClauseFastPathTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.profile = AsyncMock(return_value={"has_profile": False})
        self.products = AsyncMock(return_value=[PRODUCT])
        self.retrieve = AsyncMock(return_value=[
            SimpleNamespace(product_id=16, clause_name=PRODUCT.clause_name, section_path=[], content=text)
            for text in ("年度一般医疗保险金额为300万元。", "年度重大疾病医疗保险金额为600万元。")
        ])
        self.enterContext(agent_deps_scope(
            session_factory=_session,
            insurance_plan_service_builder=lambda _: SimpleNamespace(find_personal_profile=self.profile),
            product_service_builder=lambda _: SimpleNamespace(list_products=self.products),
        ))
        self.enterContext(patch("app.rag.retriever", SimpleNamespace(retrieve=self.retrieve)))
        self.enterContext(patch.object(capabilities, "retrieval", True))
        self.enterContext(patch.object(settings.rag, "clause_fast_path", True))

    async def run_advisor(self, model, question=QUESTION, **state):
        with patch.object(insurance_advisor, "build_chat_model", return_value=model):
            agent = insurance_advisor.init_insurance_advisor(checkpointer=InMemorySaver())
        return await agent.ainvoke(
            {"messages": [HumanMessage(question)], **state},
            {"configurable": {"thread_id": str(uuid4())}}, context=InsuranceAgentContext(user_id=7),
        )

    async def test_same_sources_and_answer_with_one_instead_of_three_advisor_calls(self):
        sql = (eval_e2e.ROOT / "deploy/postgres/init/01-init-biz-schema.sql").read_text(encoding="utf-8")
        rows = re.findall(r"^\((\d+), '([^']+)', '([^']+\.(?:md|pdf))', '([^']+)', '([^']+)',", sql, re.M)
        catalogue = {
            int(pid): SimpleNamespace(id=int(pid), name=name, clause_name=clause, category=category,
                                      insurer=insurer, status="active")
            for pid, name, clause, category, insurer in rows
        }
        self.products.return_value = list(catalogue.values())
        cases = eval_e2e.load_benchmark(eval_e2e.ROOT / "docs/evaluation/clause-regression.jsonl")
        direct = [row for row in cases if row["category"] == "clause_qa"]
        self.assertEqual(len(direct), 8)
        for case in direct:
            with self.subTest(case=case["id"]):
                await self.compare_paths(case, catalogue[case["product_id"]])

    async def compare_paths(self, case, product):
        self.retrieve.reset_mock()
        self.profile.reset_mock()
        self.retrieve.return_value = [
            SimpleNamespace(product_id=product.id, clause_name=product.clause_name,
                            section_path=[item["section"]], content=item["text"])
            for item in case["evidence"]
        ]
        # 固定两条路径的检索结果和最终回答；不把脚本模型的正确性或耗时当作真实指标。
        answer = "\n".join(f"{e['text']}[ref-{i:03d}]" for i, e in enumerate(case["evidence"], 1))
        fast = ScriptedModel([AIMessage(answer)])
        result = await self.run_advisor(fast, case["query"])
        self.profile.assert_not_awaited()
        self.retrieve.assert_awaited_once()
        self.assertEqual(self.retrieve.await_args.args[2], product.id)
        self.assertEqual(len(fast.inputs), 1)
        self.assertFalse(fast.bindings)
        self.assertNotIn("save_insurance_plan", str(fast.inputs))
        self.assertIn("ref-001", str(fast.inputs))
        self.assertFalse(result.get("pending_draft"))
        self.assertFalse(result.get("personal_profile_checked"))
        slow = ScriptedModel([
            AIMessage("", tool_calls=[dict(name="resolve_product_by_name", args={"name": product.name}, id="r")]),
            AIMessage("", tool_calls=[dict(name="query_product_clause", args={"product_id": product.id, "query": case["query"]}, id="c")]),
            AIMessage(answer),
        ])
        with patch.object(settings.rag, "clause_fast_path", False):
            baseline = await self.run_advisor(slow, case["query"])
        self.assertEqual(len(slow.inputs), 3)
        self.assertLess(sum(len(m.text) for seq in fast.inputs for m in seq),
                        sum(len(m.text) for seq in slow.inputs for m in seq))
        for out in (result, baseline):
            reply = out["messages"][-1]
            self.assertEqual(reply.text, answer)
            self.assertEqual(len(out["additional_info"][reply.id]), len(case["evidence"]))
        self.assertEqual(list(result["additional_info"].values()), list(baseline["additional_info"].values()))

    async def test_ambiguous_short_mixed_and_followup_questions_use_normal_agent(self):
        for question in ("安心百万医疗险等待期多久？", "对比甲和乙的等待期多久？", "这款的免赔额是多少？",
                         "安心百万医疗险2026家庭版等待期多久？再帮我生成方案", "我要理赔"):
            with self.subTest(question=question):
                model = ScriptedModel([AIMessage("请补充产品信息。")])
                await self.run_advisor(model, question)
                self.assertTrue(model.bindings)
        self.products.return_value = [PRODUCT, SimpleNamespace(**(vars(PRODUCT) | {"id": 99}))]
        await self.run_advisor(ScriptedModel([AIMessage("请明确产品名称。")]))
        self.retrieve.assert_not_awaited()

    async def test_lookup_failures_and_no_evidence_do_not_generate_an_answer(self):
        for rows, error, expected in (([], None, NO_MATCH), ([], TimeoutError(), UNAVAILABLE)):
            self.retrieve.return_value = rows
            self.retrieve.side_effect = error
            model = ScriptedModel([])
            out = await self.run_advisor(model, "请问《安心百万医疗险2026（家庭版）》的等待期是多久？")
            self.assertIn(expected, out["messages"][-1].text)
            self.assertFalse(model.inputs)

    async def test_swapped_values_and_unrequested_tools_cannot_escape_the_read_only_path(self):
        for answer in (AIMessage("一般医疗600万元[ref-001]，重疾医疗300万元[ref-002]。"),
                       AIMessage("已为您生成方案草稿[ref-001]。"), AIMessage("已为您投保[ref-001]。"),
                       AIMessage("", tool_calls=[dict(name="save_insurance_plan", args={}, id="w")])):
            model = ScriptedModel([answer])
            out = await self.run_advisor(model)
            self.assertFalse(out.get("pending_draft"))
            self.assertFalse(out.get("retry_state"))
            self.assertFalse(out["messages"][-1].tool_calls)
            self.assertNotIn("600万元", out["messages"][-1].text)
            self.assertNotIn("已为您", out["messages"][-1].text)
            self.assertTrue(out["messages"][-1].text)
