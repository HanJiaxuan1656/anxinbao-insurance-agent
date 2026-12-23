"""阶段二多智能体基类、工具熔断、流式/历史一致性与图内引用落盘测试。"""

import ast
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents.dependencies import agent_deps_scope
from app.agents import claim_agent, human_handoff, insurance_advisor, middleware


@asynccontextmanager
async def _dummy_session():
    yield None
from app.agents.schemas import InsuranceAgentContext
from app.agents.stream_adapter import AgentStreamAdapter, StreamTextDelta, StreamTextReplace
from app.agents.tools import query_product_clause
from app.agents.workflows import plan as plan_workflow
from app.agents.workflows.interrupt_specs import (
    INTERRUPT_SPECS,
    extract_interrupt_type,
    format_decision_message,
)
from app.modules.chat_thread.service import ChatThreadService


CHAT_SERVICE_PATH = (
    Path(__file__).resolve().parents[1]
    / "app"
    / "modules"
    / "chat"
    / "service.py"
)


class Stage2AgentsTests(unittest.IsolatedAsyncioTestCase):
    def test_chat_service_no_longer_imports_claim_or_ticket_schemas(self):
        tree = ast.parse(
            CHAT_SERVICE_PATH.read_text(encoding="utf-8"),
            filename=str(CHAT_SERVICE_PATH),
        )
        imported = [
            node.module
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        ]
        self.assertFalse(
            any("claim" in mod or "human_ticket" in mod for mod in imported),
            f"ChatService 不应再耦合理赔或工单 schema：{imported}",
        )
        self.assertEqual(
            set(INTERRUPT_SPECS),
            {"plan_confirm", "handoff_confirm", "claim_confirm"},
        )
        self.assertEqual(extract_interrupt_type({"claim": {}}), "claim_confirm")
        self.assertIn(
            "提交人工服务工单",
            format_decision_message("handoff_confirm", {"action": "approve"}),
        )

    async def test_tool_round_guard_stops_excessive_loops(self):
        guard = middleware.build_tool_round_guard(
            max_rounds=middleware.MAX_ADVISOR_TOOL_ROUNDS,
            limit_reply=middleware.ADVISOR_TOOL_LIMIT_REPLY,
            log_label="保险顾问",
            name="TestToolRoundGuardMiddleware",
        )
        too_many = [HumanMessage(content="帮我推荐保险")]
        for idx in range(middleware.MAX_ADVISOR_TOOL_ROUNDS):
            too_many.append(
                AIMessage(
                    content="",
                    tool_calls=[{"name": "query_candidate_products", "args": {}, "id": f"c{idx}"}],
                )
            )
            too_many.append(ToolMessage(content="[]", tool_call_id=f"c{idx}"))

        under_limit = too_many[:-2]
        self.assertIsNone(
            await guard.abefore_model({"messages": under_limit}, SimpleNamespace())
        )
        tripped = await guard.abefore_model({"messages": too_many}, SimpleNamespace())
        self.assertIsNotNone(tripped)
        self.assertEqual(tripped["jump_to"], "end")
        self.assertIn("已达上限", tripped["messages"][0].content)

    async def test_claim_agent_uses_unified_create_agent_and_persists_clause_sources_in_graph(self):
        class ClauseThenAnswerModel:
            def __init__(self) -> None:
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return AIMessage(
                        id="run-tool",
                        content="我先为您查一下条款。",
                        tool_calls=[{
                            "name": query_product_clause.name,
                            "args": {"query": "等待期", "product_id": 1},
                            "id": "tc-1",
                        }],
                    )
                return AIMessage(id="run-final", content="等待期为90天[ref-001]。")

        clause = SimpleNamespace(
            product_id=1, clause_name="条款.pdf", section_path=["等待期"], content="等待期90天"
        )
        with (
            patch.object(claim_agent, "build_chat_model", return_value=ClauseThenAnswerModel()),
            patch("app.rag.retriever", SimpleNamespace(retrieve=AsyncMock(return_value=[clause]))),
        ):
            graph = claim_agent.init_claim_agent(checkpointer=InMemorySaver())
            result = await graph.ainvoke(
                {"messages": [HumanMessage(content="理赔等待期多久？")]},
                {"configurable": {"thread_id": str(uuid4())}},
            )

        tool_msg = next(m for m in result["messages"] if isinstance(m, AIMessage) and m.tool_calls)
        self.assertEqual(tool_msg.content, "")
        final_msg = result["messages"][-1]
        self.assertTrue(final_msg.id)
        self.assertIn("等待期为90天[ref-001]", final_msg.content)
        self.assertIn(final_msg.id, result["additional_info"])
        self.assertEqual(result["additional_info"][final_msg.id]["ref-001"]["content"], "等待期90天")

    async def test_substantive_pre_tool_text_matches_between_checkpoint_history_and_stream(self):
        class SplitResponseModel:
            def __init__(self) -> None:
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return AIMessage(
                        id="ai-pre-tool",
                        content="可以。当前保费已在您的预算范围内。",
                        tool_calls=[{
                            "name": "list_my_policies",
                            "args": {},
                            "id": "tc-p",
                        }],
                    )
                return AIMessage(id="ai-after", content="以下是匹配的候选产品。")

        fake_policy_svc = SimpleNamespace(
            list_policies_paged=AsyncMock(return_value=SimpleNamespace(items=[], total_pages=1))
        )
        thread_id = uuid4()
        with (
            patch.object(claim_agent, "build_chat_model", return_value=SplitResponseModel()),
            agent_deps_scope(
                session_factory=lambda: _dummy_session(),
                policy_service_builder=lambda _session: fake_policy_svc,
            ),
        ):
            graph = claim_agent.init_claim_agent(checkpointer=InMemorySaver())
            result = await graph.ainvoke(
                {"messages": [HumanMessage(content="查下保单")]},
                {"configurable": {"thread_id": str(thread_id)}},
                context=SimpleNamespace(user_id=7, thread_id=thread_id),
            )
        tool_msg = next(m for m in result["messages"] if isinstance(m, AIMessage) and m.tool_calls)
        # 实质性前置文案（非工具过渡语）在检查点得以保留，避免与 SSE 流分裂
        self.assertEqual(tool_msg.content, "可以。当前保费已在您的预算范围内。")

        snapshot = SimpleNamespace(
            values={
                "messages": result["messages"],
                "additional_info": result.get("additional_info", {}),
            },
            interrupts=(),
            tasks=(),
        )
        svc = ChatThreadService(SimpleNamespace(), SimpleNamespace(aget_state=AsyncMock(return_value=snapshot)))
        svc.repository = SimpleNamespace(find_owned=AsyncMock(return_value=SimpleNamespace(id=thread_id)))
        history = await svc.get_history(thread_id, 7)
        self.assertEqual([m.role for m in history.messages], ["user", "assistant"])
        self.assertEqual(
            history.messages[1].content,
            "可以。当前保费已在您的预算范围内。\n\n以下是匹配的候选产品。",
        )

    async def test_stream_adapter_skips_redundant_aupdate_state_when_graph_already_persisted_info(self):
        final_msg = AIMessage(id="ai-in-graph", content="等待期为90天[ref-001]。")
        sources = {"ref-001": {"content": "等待期90天"}}

        class GraphWithPersistedInfo:
            async def astream(self, *args, **kwargs):
                yield ((), "custom", {"type": "additional_info", "data": sources})
                yield ((), "messages", (AIMessageChunk(id="ai-in-graph", content="等待期为90天[ref-001]。"), {"langgraph_node": "claim"}))

            async def aget_state(self, config):
                return SimpleNamespace(
                    values={"messages": [final_msg], "additional_info": {"ai-in-graph": sources}},
                    interrupts=(SimpleNamespace(value={"interrupt_type": "plan_confirm", "draft_id": "d-1"}),),
                    next=("confirm_plan",),
                    tasks=(),
                )

            aupdate_state = AsyncMock()

        fake_graph = GraphWithPersistedInfo()
        adapter = AgentStreamAdapter(fake_graph)
        run = adapter.open_stream(
            {"messages": [HumanMessage(content="测试")]},
            {"configurable": {"thread_id": str(uuid4())}},
            context=SimpleNamespace(user_id=7, thread_id=uuid4()),
        )
        events = [ev async for ev in run]
        self.assertTrue(events)
        fake_graph.aupdate_state.assert_not_awaited()

    async def test_all_workflow_subgraphs_use_unified_create_agent_architecture(self):
        class AdvisorClauseModel:
            def __init__(self) -> None:
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return AIMessage(
                        id="adv-tool",
                        content="好的，我先帮您查一下。",
                        tool_calls=[{
                            "name": query_product_clause.name,
                            "args": {"query": "免赔额", "product_id": 1},
                            "id": "tc-adv-1",
                        }],
                    )
                return AIMessage(id="adv-final", content="免赔额为1万元[ref-001]。")

        dummy_model = SimpleNamespace(bind_tools=lambda *args, **kwargs: None)
        with (
            patch.object(insurance_advisor, "build_chat_model", return_value=dummy_model),
            patch.object(claim_agent, "build_chat_model", return_value=dummy_model),
            patch.object(human_handoff, "build_chat_model", return_value=dummy_model),
        ):
            adv_graph = insurance_advisor.init_insurance_advisor()
            claim_graph = claim_agent.init_claim_agent()
            handoff_graph = human_handoff.init_human_handoff_agent()

        self.assertIn("AdvisorTurnFinalizeMiddleware.after_agent", adv_graph.nodes)
        self.assertIn("PlanGuardrailMiddleware.after_agent", adv_graph.nodes)
        self.assertIn("ClaimTurnFinalizeMiddleware.after_agent", claim_graph.nodes)
        self.assertIn("ClaimDraftStopMiddleware.before_model", claim_graph.nodes)
        self.assertIn("HandoffTurnFinalizeMiddleware.after_agent", handoff_graph.nodes)
        self.assertIn("HandoffDraftStopMiddleware.before_model", handoff_graph.nodes)

        # 验证顾问子图同样在图内落盘 additional_info 且清洗内部循环过渡语
        clause = SimpleNamespace(
            product_id=1, clause_name="条款.pdf", section_path=["免赔额"], content="免赔额1万"
        )
        profile_svc = SimpleNamespace(find_personal_profile=AsyncMock(return_value={"profiles": [], "has_profile": False}))
        with (
            patch.object(insurance_advisor, "build_chat_model", return_value=AdvisorClauseModel()),
            agent_deps_scope(
                session_factory=lambda: _dummy_session(),
                insurance_plan_service_builder=lambda _session: profile_svc,
            ),
            patch("app.rag.retriever", SimpleNamespace(retrieve=AsyncMock(return_value=[clause]))),
        ):
            graph = insurance_advisor.init_insurance_advisor(checkpointer=InMemorySaver())
            out = await graph.ainvoke(
                {"messages": [HumanMessage(content="免赔额多少？")]},
                {"configurable": {"thread_id": str(uuid4())}},
                context=SimpleNamespace(user_id=7, thread_id=uuid4()),
            )
        tool_msg = next(
            m for m in out["messages"]
            if isinstance(m, AIMessage) and any(c["name"] == "query_product_clause" for c in m.tool_calls)
        )
        self.assertEqual(tool_msg.content, "")
        reply = out["messages"][-1]
        self.assertEqual(out["additional_info"][reply.id]["ref-001"]["content"], "免赔额1万")

    async def test_handoff_agent_allows_sensitive_keyword_without_clause_tool(self):
        class HandoffReplyModel:
            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                return AIMessage(id="hf-1", content="请提供您的姓名和电话，我帮您登记理赔材料咨询工单。")

        with patch.object(human_handoff, "build_chat_model", return_value=HandoffReplyModel()):
            graph = human_handoff.init_human_handoff_agent()
            out = await graph.ainvoke(
                {"messages": [HumanMessage(content="我想转人工咨询理赔材料")]},
                context=SimpleNamespace(user_id=7, thread_id=uuid4()),
            )
        self.assertIn("理赔材料咨询工单", out["messages"][-1].text)

    async def test_advisor_strips_stale_refs_from_prior_turns_before_calling_model(self):
        seen_inputs = []

        class RecordingAdvisorModel:
            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                seen_inputs.append(messages)
                return AIMessage(id="adv-next", content="已了解，请问您的预算范围是多少？")

        profile_svc = SimpleNamespace(find_personal_profile=AsyncMock(return_value={"profiles": [], "has_profile": False}))
        with (
            patch.object(insurance_advisor, "build_chat_model", return_value=RecordingAdvisorModel()),
            agent_deps_scope(
                session_factory=lambda: _dummy_session(),
                insurance_plan_service_builder=lambda _session: profile_svc,
            ),
        ):
            graph = insurance_advisor.init_insurance_advisor()
            out = await graph.ainvoke(
                {
                    "personal_profile_checked": True,
                    "messages": [
                        HumanMessage(content="等待期多久？"),
                        AIMessage(id="adv-prev", content="等待期为90天[ref-001]。"),
                        HumanMessage(content="帮我推荐类似产品"),
                    ],
                },
                context=SimpleNamespace(user_id=7, thread_id=uuid4()),
            )

        self.assertEqual(len(seen_inputs), 1)
        prior_ai = next(m for m in seen_inputs[0] if isinstance(m, AIMessage))
        self.assertEqual(prior_ai.content, "等待期为90天。")
        # 原始状态中的引用角标保持完整，只对入模投影副本剥离。
        self.assertEqual(out["messages"][1].content, "等待期为90天[ref-001]。")

    async def test_claim_retry_with_hint_strips_hint_and_clears_anchor_when_draft_saved(self):
        class RetryDraftModel:
            def __init__(self) -> None:
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return AIMessage(
                        id="cl-call-draft",
                        content="",
                        tool_calls=[{
                            "name": "save_claim_draft",
                            "args": {
                                "claim": {
                                    "policy_id": str(uuid4()),
                                    "description": "住院治疗申请理赔",
                                }
                            },
                            "id": "tc-cl-2",
                        }],
                    )
                return AIMessage(id="cl-never", content="不应触发第二次推理")

        thread_id = uuid4()
        with patch.object(claim_agent, "build_chat_model", return_value=RetryDraftModel()):
            graph = claim_agent.init_claim_agent(checkpointer=InMemorySaver())
            out = await graph.ainvoke(
                {
                    "messages": [HumanMessage(content="我要办理住院理赔")],
                    "retry_state": {"kind": "claim", "count": 1, "hint": "请核对保单后重新提交草稿"},
                    "pending_draft": None,
                },
                {"configurable": {"thread_id": str(thread_id)}},
                context=InsuranceAgentContext(user_id=7, thread_id=thread_id),
            )

        self.assertEqual(out["pending_draft"]["kind"], "claim")
        self.assertEqual(out["retry_state"], {"kind": "claim", "count": 1, "hint": None})
        self.assertIsNone(out.get("retry_anchor"))

    async def test_claim_retry_with_hint_clears_retry_state_when_exiting_without_draft(self):
        class RetryFollowupModel:
            def __init__(self) -> None:
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return AIMessage(
                        id="cl-q-1",
                        content="",
                        tool_calls=[{
                            "name": query_product_clause.name,
                            "args": {"query": "等待期", "product_id": 1},
                            "id": "tc-cl-q",
                        }],
                    )
                return AIMessage(id="cl-ask", content="等待期为90天[ref-001]，请先确认具体的出险时间。")

        clause = SimpleNamespace(
            product_id=1, clause_name="条款.pdf", section_path=["等待期"], content="等待期90天"
        )
        thread_id = uuid4()
        with (
            patch.object(claim_agent, "build_chat_model", return_value=RetryFollowupModel()),
            patch("app.rag.retriever", SimpleNamespace(retrieve=AsyncMock(return_value=[clause]))),
        ):
            graph = claim_agent.init_claim_agent(checkpointer=InMemorySaver())
            out = await graph.ainvoke(
                {
                    "messages": [HumanMessage(content="我要理赔")],
                    "retry_state": {"kind": "claim", "count": 1, "hint": "缺少有效保单说明"},
                    "pending_draft": None,
                },
                {"configurable": {"thread_id": str(thread_id)}},
                context=InsuranceAgentContext(user_id=7, thread_id=thread_id),
            )

        self.assertIsNone(out.get("retry_state"))
        self.assertIsNone(out.get("retry_anchor"))
        reply = out["messages"][-1]
        self.assertEqual(out["additional_info"][reply.id]["ref-001"]["content"], "等待期90天")

    async def test_handoff_retry_with_hint_cleans_retry_state_for_draft_and_followup(self):
        class FollowupModel:
            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                return AIMessage(id="hf-ask", content="请先补充您的联系电话。")

        class DraftModel:
            def __init__(self) -> None:
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return AIMessage(
                        id="hf-draft",
                        content="",
                        tool_calls=[{
                            "name": "save_handoff_draft",
                            "args": {
                                "ticket": {
                                    "contact_name": "张三",
                                    "contact_phone": "13800138000",
                                    "reason": "我想咨询住院理赔材料",
                                    "category": "理赔咨询",
                                }
                            },
                            "id": "tc-hf-1",
                        }],
                    )
                return AIMessage(id="hf-never", content="不应触发第二次推理")

        thread_id = uuid4()
        ctx = InsuranceAgentContext(user_id=7, thread_id=thread_id)
        with patch.object(human_handoff, "build_chat_model", return_value=FollowupModel()):
            graph = human_handoff.init_human_handoff_agent(checkpointer=InMemorySaver())
            out_followup = await graph.ainvoke(
                {
                    "messages": [HumanMessage(content="我要转人工")],
                    "retry_state": {"kind": "handoff", "count": 1, "hint": "缺少联系电话"},
                },
                {"configurable": {"thread_id": str(thread_id)}},
                context=ctx,
            )
        self.assertIsNone(out_followup.get("retry_state"))
        self.assertIsNone(out_followup.get("retry_anchor"))

        with patch.object(human_handoff, "build_chat_model", return_value=DraftModel()):
            graph = human_handoff.init_human_handoff_agent(checkpointer=InMemorySaver())
            out_draft = await graph.ainvoke(
                {
                    "messages": [HumanMessage(content="张三，13800138000，我想咨询住院理赔材料")],
                    "retry_state": {"kind": "handoff", "count": 1, "hint": "联系电话有误，请修正后重试"},
                },
                {"configurable": {"thread_id": str(uuid4())}},
                context=ctx,
            )
        self.assertEqual(out_draft["pending_draft"]["kind"], "handoff")
        self.assertEqual(out_draft["retry_state"], {"kind": "handoff", "count": 1, "hint": None})
        self.assertIsNone(out_draft.get("retry_anchor"))

    async def test_stream_adapter_streams_real_claim_and_handoff_subgraphs(self):
        class StreamingModel:
            def __init__(self, reply_text: str) -> None:
                self._reply_text = reply_text

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                return AIMessage(id=f"ai-{uuid4().hex[:6]}", content=self._reply_text)

            async def astream(self, messages, **kwargs):
                yield AIMessageChunk(id="stream-1", content=self._reply_text)

        ctx = InsuranceAgentContext(user_id=7, thread_id=uuid4())
        with patch.object(claim_agent, "build_chat_model", return_value=StreamingModel("请说明需要理赔的保单与出险时间。")):
            claim_graph = claim_agent.init_claim_agent(checkpointer=InMemorySaver())
            claim_run = AgentStreamAdapter(claim_graph).open_stream(
                {"messages": [HumanMessage(content="我要办理理赔")]},
                {"configurable": {"thread_id": str(uuid4())}},
                context=ctx,
            )
            claim_events = [ev async for ev in claim_run]
        self.assertEqual(
            "".join(ev.text for ev in claim_events if isinstance(ev, StreamTextDelta)),
            "请说明需要理赔的保单与出险时间。",
        )

        with patch.object(human_handoff, "build_chat_model", return_value=StreamingModel("请提供您的姓名与有效联系电话。")):
            handoff_graph = human_handoff.init_human_handoff_agent(checkpointer=InMemorySaver())
            handoff_run = AgentStreamAdapter(handoff_graph).open_stream(
                {"messages": [HumanMessage(content="我要转人工")]},
                {"configurable": {"thread_id": str(uuid4())}},
                context=ctx,
            )
            handoff_events = [ev async for ev in handoff_run]
        self.assertEqual(
            "".join(ev.text for ev in handoff_events if isinstance(ev, StreamTextDelta)),
            "请提供您的姓名与有效联系电话。",
        )

    async def test_stream_adapter_streams_under_active_retrieval_and_emits_replace_on_rewrite(self):
        from app.core.capabilities import capabilities

        class RewrittenStreamGraph:
            async def astream(self, *args, **kwargs):
                yield (
                    ("recommendation_plan:1",),
                    "messages",
                    (AIMessageChunk(id="ai-raw", content="可以报销。"), {"langgraph_node": "model"}),
                )

            async def aget_state(self, config):
                return SimpleNamespace(
                    values={
                        "messages": [
                            AIMessage(id="ai-raw", content="缺少可核实的本轮条款依据，请明确具体产品及保障问题。")
                        ],
                        "additional_info": {},
                    },
                    interrupts=(),
                    next=(),
                    tasks=(),
                )

        run = AgentStreamAdapter(RewrittenStreamGraph()).open_stream(
            {"messages": [HumanMessage(content="这款能报销牙科吗？")]},
            {"configurable": {"thread_id": str(uuid4())}},
            context=InsuranceAgentContext(user_id=7, thread_id=uuid4()),
        )
        with patch.object(capabilities, "retrieval", True):
            events = [ev async for ev in run]

        self.assertEqual(
            events,
            [
                StreamTextDelta(text="可以报销。"),
                StreamTextReplace(text="缺少可核实的本轮条款依据，请明确具体产品及保障问题。"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
