"""阶段二多智能体基类、工具熔断、流式/历史一致性与图内引用落盘测试。"""

import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents import claim_agent, human_handoff, middleware
from app.agents.stream_adapter import AgentStreamAdapter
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

    async def test_guard_advisor_tool_rounds_stops_excessive_loops(self):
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
            await middleware.guard_advisor_tool_rounds.abefore_model(
                {"messages": under_limit}, SimpleNamespace()
            )
        )
        tripped = await middleware.guard_advisor_tool_rounds.abefore_model(
            {"messages": too_many}, SimpleNamespace()
        )
        self.assertIsNotNone(tripped)
        self.assertEqual(tripped["jump_to"], "end")
        self.assertIn("已达上限", tripped["messages"][0].content)

    async def test_claim_agent_inherits_base_tool_agent_and_persists_clause_sources_in_graph(self):
        class ClauseThenAnswerModel:
            def __init__(self) -> None:
                self.calls = 0

            def bind_tools(self, tools):
                return self

            async def astream(self, messages):
                self.calls += 1
                if self.calls == 1:
                    yield AIMessageChunk(
                        id="run-tool",
                        content="我先为您查一下条款。",
                        tool_call_chunks=[{
                            "name": query_product_clause.name,
                            "args": '{"query": "等待期", "product_id": 1}',
                            "id": "tc-1",
                            "index": 0,
                        }],
                    )
                    return
                yield AIMessageChunk(id="run-final", content="等待期为90天[ref-001]。")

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

        final_msg = result["messages"][-1]
        self.assertTrue(final_msg.id)
        self.assertIn("等待期为90天[ref-001]", final_msg.content)
        self.assertIn(final_msg.id, result["additional_info"])
        self.assertEqual(result["additional_info"][final_msg.id]["ref-001"]["content"], "等待期90天")

    async def test_substantive_pre_tool_text_matches_between_checkpoint_history_and_stream(self):
        class SplitChunkModel:
            def bind_tools(self, tools):
                return self

            async def astream(self, messages):
                yield AIMessageChunk(content="可以。当前保费已在您的预算范围内。")
                yield AIMessageChunk(
                    content="",
                    tool_call_chunks=[{
                        "name": "list_my_policies",
                        "args": "{}",
                        "id": "tc-p",
                        "index": 0,
                    }],
                )

        with patch.object(claim_agent, "build_chat_model", return_value=SplitChunkModel()):
            agent = claim_agent.ClaimAgent()
        step_out = await agent.handle_claim({"messages": [HumanMessage(content="查下保单")]})
        tool_msg = step_out["messages"][0]
        # 实质性前置文案（非工具过渡语）在检查点得以保留，避免与 SSE 流分裂
        self.assertEqual(tool_msg.content, "可以。当前保费已在您的预算范围内。")

        thread_id = uuid4()
        snapshot = SimpleNamespace(
            values={
                "messages": [
                    HumanMessage(content="查下保单"),
                    tool_msg,
                    AIMessage(id="ai-after", content="以下是匹配的候选产品。"),
                ],
                "additional_info": {},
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

    def test_handoff_agent_also_uses_base_tool_agent(self):
        self.assertTrue(issubclass(claim_agent.ClaimAgent, claim_agent.BaseToolAgent))
        self.assertTrue(issubclass(human_handoff.HumanHandoffAgent, human_handoff.BaseToolAgent))
        # 验证 _finalize_recommendation 能直接在输出里挂入 additional_info
        out = plan_workflow._finalize_recommendation(
            None,
            {
                "messages": [
                    ToolMessage(
                        name=query_product_clause.name,
                        content='{"ref-001": {"content": "免赔额1万"}}',
                        tool_call_id="tc-1",
                    ),
                    AIMessage(content="免赔额为1万元[ref-001]。"),
                ]
            },
            0,
        )
        reply = out["messages"][-1]
        self.assertTrue(reply.id)
        self.assertEqual(out["additional_info"][reply.id]["ref-001"]["content"], "免赔额1万")


if __name__ == "__main__":
    unittest.main()
