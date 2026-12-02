"""Offline public-stream boundaries for internal insurance agent work."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from app.agents.schemas import InsuranceAgentState
from app.modules.chat.schemas import ChatRequest
from app.modules.chat.service import ChatService
from app.modules.chat_thread.service import ChatThreadService
from test_chat_regressions import MemoryOperations, Sessions


class ScriptedGraph:
    """Supply graph boundary events without model, network, or database work."""

    def __init__(self, events=(), messages=(), before=()):
        self.events = list(events)
        self.messages = list(messages)
        self.before = list(before)
        self.started = False
        self.additional_info = {}
        self.inputs = []

    async def aget_state(self, config):
        return SimpleNamespace(
            values={
                "messages": list(self.messages if self.started else self.before),
                "additional_info": self.additional_info,
            },
            interrupts=(), tasks=(),
        )

    async def astream(self, *args, **kwargs):
        self.inputs.append(args[0])
        self.started = True
        for event in self.events:
            yield event

    async def aupdate_state(self, config, values):
        self.additional_info.update(values.get("additional_info", {}))


def message_event(text, *, node="model", tags=(), marked=False, namespace=()):
    return (namespace, "messages", (
        AIMessageChunk(
            content=text,
            additional_kwargs={"context_internal": True} if marked else {},
        ),
        {"langgraph_node": node, "tags": list(tags)},
    ))

def info_event(data):
    return (("research:run-1",), "custom", {"type": "additional_info", "data": data})


class InternalAgentStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.operations = MemoryOperations()
        self.enterContext(patch("app.modules.chat.service.thread_operation", self.operations.operation))
        self.enterContext(patch("app.modules.chat.service.logger"))
        self.sessions = Sessions()
        self.request = ChatRequest(thread_id=uuid4(), message="比较医疗险")

    async def run_stream(self, graph):
        service = ChatService(graph, self.sessions)
        try:
            stream = await service.prepare_chat(7, self.request)
            return [event async for event in stream]
        finally:
            await service.aclose()

    async def test_internal_model_tags_and_message_markers_do_not_leak_public_text(self):
        graph = ScriptedGraph(
            events=[
                *[message_event(
                    f"private {node}", node=node, tags=["insurance_internal"],
                    namespace=(f"{node}:run-1",),
                ) for node in ("research", "case_extraction", "planner", "review")],
                message_event("private marked response", marked=True),
                message_event("公开的顾问回复"),
            ],
            messages=[AIMessage("公开的顾问回复", id="public-answer")],
        )
        events = await self.run_stream(graph)
        self.assertEqual([event.data for event in events if event.event == "message"], ["公开的顾问回复"])
        self.assertEqual(events[-1].event, "done")

    async def test_final_fallback_and_source_anchor_skip_internal_checkpoint_messages(self):
        source = {"ref-101": {"content": "等待期90天", "product_id": 11}}
        graph = ScriptedGraph(
            events=[info_event(source)],
            messages=[
                AIMessage("公开方案说明", id="public-answer"),
                AIMessage("private review result", id="internal-review", additional_kwargs={"context_internal": True}),
            ],
        )
        events = await self.run_stream(graph)
        self.assertEqual([event.data for event in events if event.event == "message"], ["公开方案说明"])
        self.assertEqual(graph.additional_info, {"public-answer": source})

    async def test_internal_only_turn_does_not_reuse_an_old_public_source_anchor(self):
        old = AIMessage("上一轮公开说明", id="old-answer")
        graph = ScriptedGraph(
            events=[info_event({"ref-101": {"content": "内部研究来源"}})],
            before=[old],
            messages=[old, AIMessage("private review", id="internal-review", additional_kwargs={"context_internal": True})],
        )
        events = await self.run_stream(graph)
        self.assertEqual([event.data for event in events if event.event == "message"], [])
        self.assertEqual(graph.additional_info, {})

    async def test_workflow_stages_stream_and_persist_in_order_without_losing_sources(self):
        running = {"stage": "research", "status": "running", "message": "正在核验产品"}
        done = {"stage": "research", "status": "completed", "message": "产品核验完成"}
        source_one = {"ref-101": {"content": "等待期90天"}}
        source_two = {"ref-102": {"content": "年度免赔额1万元"}}
        payloads = [source_one, {"workflow_stage": running}, {"workflow_stage": running}, source_two, {"workflow_stage": done}, {"workflow_stage": running}]
        graph = ScriptedGraph(
            events=[*[info_event(payload) for payload in payloads], message_event("公开回复")],
            messages=[AIMessage("公开回复", id="public-answer")],
        )
        events = await self.run_stream(graph)
        stopped = {"stage": "stopped", "status": "completed", "message": "本轮处理已结束，请查看顾问回复。"}
        self.assertEqual([event.data for event in events if event.event == "additional_info"],
                         [*payloads, {"workflow_stage": stopped}])
        self.assertEqual(graph.additional_info["public-answer"], {
            **source_one, **source_two, "workflow_stages": [running, done, running, stopped],
        })

    async def test_normal_completion_closes_a_stage_left_running_without_a_confirmation(self):
        running = {"stage": "planning", "status": "running", "message": "正在规划组合"}
        graph = ScriptedGraph(events=[info_event({"workflow_stage": running}), message_event("请补充被保险人年龄")],
                              messages=[AIMessage("请补充被保险人年龄", id="public-answer")])
        events = await self.run_stream(graph)
        stopped = {"stage": "stopped", "status": "completed", "message": "本轮处理已结束，请查看顾问回复。"}
        self.assertEqual(events[-2].event, "additional_info")
        self.assertEqual(events[-2].data, {"workflow_stage": stopped})
        self.assertEqual(events[-1].event, "done")
        self.assertEqual(graph.additional_info["public-answer"]["workflow_stages"], [running, stopped])

    async def test_real_graph_preserves_a_research_stage_repeated_after_review(self):
        running = {"stage": "research", "status": "running", "message": "正在核验产品"}
        returned = {"stage": "review", "status": "blocked", "message": "需要补查免责"}
        completed = {"stage": "research", "status": "completed", "message": "补查完成"}

        async def workflow(state):
            writer = get_stream_writer()
            for stage in (running, running, returned, running, completed):
                writer({"type": "additional_info", "data": {"workflow_stage": stage}})
            return {"messages": [AIMessage("已按补查结果调整方案", id="public-answer")]}

        builder = StateGraph(InsuranceAgentState)
        builder.add_node("workflow", workflow)
        builder.add_edge(START, "workflow")
        builder.add_edge("workflow", END)
        graph = builder.compile(checkpointer=InMemorySaver())
        events = await self.run_stream(graph)
        snapshot = await graph.aget_state({"configurable": {"thread_id": str(self.request.thread_id)}})
        self.assertEqual(snapshot.values["additional_info"]["public-answer"]["workflow_stages"],
                         [running, returned, running, completed])
        self.assertEqual(len([event for event in events if event.event == "additional_info"]), 5)

    async def test_real_handoff_card_keeps_sources_and_interrupt_through_approve_or_discard(self):
        for action in ("approve", "discard"):
            with self.subTest(action=action):
                draft_id = uuid4().hex
                decisions = []
                source = {"ref-handoff": {"content": "用户已明确申请人工服务"}}
                stage = {"stage": "handoff", "status": "completed", "message": "已整理人工服务信息"}

                async def collect(state):
                    writer = get_stream_writer()
                    writer({"type": "additional_info", "data": source})
                    writer({"type": "additional_info", "data": {"workflow_stage": stage}})
                    return {"pending_handoff": {"_draft_id": draft_id},
                            "messages": [AIMessage("人工服务草稿请确认", id="handoff-answer")]}

                def confirm(state):
                    decision = interrupt({"type": "human_handoff_confirmation", "draft_id": draft_id,
                                          "ticket": {"reason": "咨询理赔问题"}})
                    decisions.append(decision["action"])
                    return {"pending_handoff": None, "messages": [AIMessage("本次人工服务处理完成", id="handoff-result")]}

                builder = StateGraph(InsuranceAgentState)
                builder.add_node("human_handoff", collect)
                builder.add_node("confirm_handoff", confirm)
                builder.add_edge(START, "human_handoff")
                builder.add_edge("human_handoff", "confirm_handoff")
                builder.add_edge("confirm_handoff", END)
                graph = builder.compile(checkpointer=InMemorySaver())
                events = await self.run_stream(graph)
                config = {"configurable": {"thread_id": str(self.request.thread_id)}}
                pending = await graph.aget_state(config)
                self.assertEqual(len(pending.interrupts), 1)
                interrupt_id = pending.interrupts[0].id
                self.assertEqual([event.data for event in events if event.event == "interrupt"], [pending.interrupts[0].value])
                self.assertEqual(pending.values["additional_info"]["handoff-answer"], {**source, "workflow_stages": [stage]})
                async with self.sessions() as session:
                    history = await ChatThreadService(session, graph).get_history(self.request.thread_id, 7)
                self.assertEqual(history.messages[-1].additional_info, {**source, "workflow_stages": [stage]})
                self.assertEqual((await graph.aget_state(config)).interrupts[0].id, interrupt_id)

                service = ChatService(graph, self.sessions)
                try:
                    stream = await service.prepare_chat(7, ChatRequest(thread_id=self.request.thread_id, decision={
                        "type": "human_handoff_confirmation", "action": action, "draft_id": draft_id,
                    }))
                    completed = [event async for event in stream]
                finally:
                    await service.aclose()
                self.assertFalse(any(event.event == "error" for event in completed))
                final = await graph.aget_state(config)
                self.assertEqual(decisions, [action])
                self.assertFalse(final.interrupts)
                self.assertIsNone(final.values["pending_handoff"])
                self.assertEqual(final.values["additional_info"]["handoff-answer"], {**source, "workflow_stages": [stage]})

    async def test_history_excludes_internal_ai_and_retry_messages(self):
        graph = ScriptedGraph(before=[
            HumanMessage("比较医疗险", id="user-request"),
            HumanMessage("private retry", additional_kwargs={"context_internal": True}),
            AIMessage("private research", additional_kwargs={"context_internal": True}),
            AIMessage("公开方案说明", id="public-answer"),
        ])
        graph.additional_info = {"public-answer": {"workflow_stages": [{"stage": "review", "status": "completed", "message": "复核完成"}]}}
        async with self.sessions() as session:
            history = await ChatThreadService(session, graph).get_history(self.request.thread_id, 7)
        self.assertEqual([(message.role, message.content) for message in history.messages], [
            ("user", "比较医疗险"), ("assistant", "公开方案说明"),
        ])
        self.assertEqual(history.messages[-1].additional_info, graph.additional_info["public-answer"])

    async def test_server_decision_marker_remains_public_in_reloaded_history(self):
        answer = AIMessage("方案已保存", id="public-answer")
        graph = ScriptedGraph(messages=[answer])
        request = ChatRequest(thread_id=self.request.thread_id, decision={
            "action": "approve", "draft_id": "a" * 32,
        })
        service = ChatService(graph, self.sessions)
        try:
            events = [event async for event in service._stream_events(7, request)]
        finally:
            await service.aclose()
        decision_message = graph.inputs[0].update["messages"][0]
        self.assertTrue(decision_message.additional_kwargs.get("context_decision"))
        self.assertFalse(decision_message.additional_kwargs.get("context_feedback"))
        self.assertFalse(decision_message.additional_kwargs.get("context_internal"))
        graph.messages = [decision_message, answer]
        async with self.sessions() as session:
            history = await ChatThreadService(session, graph).get_history(request.thread_id, 7)
        self.assertEqual([(message.role, message.content) for message in history.messages], [
            ("user", "确认保存保险方案"), ("assistant", "方案已保存"),
        ])
        self.assertEqual(events[-1].event, "done")

    async def test_rejected_decision_marks_and_retains_the_users_adjustment(self):
        graph = ScriptedGraph(messages=[AIMessage("按新预算调整", id="public-answer")])
        request = ChatRequest(thread_id=self.request.thread_id, decision={
            "action": "reject", "draft_id": "a" * 32, "reject_reason": "预算改为2000元",
        })
        service = ChatService(graph, self.sessions)
        try:
            _ = [event async for event in service._stream_events(7, request)]
        finally:
            await service.aclose()
        feedback = graph.inputs[0].update["messages"][0]
        self.assertTrue(feedback.additional_kwargs.get("context_decision"))
        self.assertTrue(feedback.additional_kwargs.get("context_feedback"))
        self.assertFalse(feedback.additional_kwargs.get("context_internal"))
        self.assertIn("预算改为2000元", feedback.text)
        graph.messages.insert(0, feedback)
        async with self.sessions() as session:
            history = await ChatThreadService(session, graph).get_history(request.thread_id, 7)
        self.assertIn("预算改为2000元", history.messages[0].content)
        self.assertEqual(history.messages[0].role, "user")


if __name__ == "__main__":
    unittest.main()
