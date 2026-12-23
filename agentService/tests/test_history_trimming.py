"""会话历史送模前裁剪、引用上限保护与 Agent 显式依赖作用域回归测试。"""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.dependencies import agent_deps_scope, get_agent_deps
from app.agents.schemas import merge_additional_info
from app.agents.workflows.common import build_dialogue_context
from app.core.config import settings


class HistoryTrimmingTests(unittest.TestCase):
    def test_trims_old_turns_while_keeping_current_turn_and_tool_chain(self) -> None:
        messages = [
            HumanMessage(content="第一轮问题"),
            AIMessage(content="第一轮回答"),
            HumanMessage(content="第二轮问题"),
            AIMessage(content="第二轮回答"),
            HumanMessage(content="第三轮问题"),
            AIMessage(
                content="",
                tool_calls=[{"name": "query_product_clause", "args": {"product_id": 1}, "id": "tc-1"}],
            ),
            ToolMessage(content="等待期90天", tool_call_id="tc-1", name="query_product_clause"),
        ]

        projected = build_dialogue_context(
            messages,
            allowed_tool_names={"query_product_clause"},
            retry_state={"kind": "plan_rework", "count": 1, "hint": "请补充预算"},
            max_history_turns=1,
            max_history_chars=5000,
        )

        contents = [m.content for m in projected if isinstance(m, (HumanMessage, AIMessage)) and m.content]
        self.assertNotIn("第一轮问题", contents)
        self.assertIn("第二轮问题", contents)
        self.assertIn("第二轮回答", contents)
        self.assertIn("第三轮问题", contents)
        self.assertIn("请补充预算", contents)
        self.assertTrue(any(isinstance(m, ToolMessage) and m.tool_call_id == "tc-1" for m in projected))

    def test_trims_history_by_char_budget_without_dropping_current_user_message(self) -> None:
        messages = [
            HumanMessage(content="旧" * 100),
            AIMessage(content="答" * 100),
            HumanMessage(content="近" * 30),
            AIMessage(content="回" * 30),
            HumanMessage(content="当前问题"),
        ]

        projected = build_dialogue_context(
            messages,
            max_history_turns=10,
            max_history_chars=80,
        )
        texts = [m.content for m in projected]
        self.assertNotIn("旧" * 100, texts)
        self.assertIn("近" * 30, texts)
        self.assertIn("回" * 30, texts)
        self.assertEqual(texts[-1], "当前问题")

    def test_merge_additional_info_evicts_oldest_entries_beyond_limit(self) -> None:
        with patch.object(settings.llm, "max_additional_info_entries", 3):
            merged = merge_additional_info(
                {"m1": {"r": 1}, "m2": {"r": 2}},
                {"m3": {"r": 3}, "m4": {"r": 4}},
            )
        self.assertEqual(list(merged.keys()), ["m2", "m3", "m4"])


class AgentDepsScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_is_isolated_across_concurrent_tasks_and_restores_on_exit(self) -> None:
        default_deps = get_agent_deps()
        marker_a = lambda _session: "A"
        marker_b = lambda _session: "B"

        async def worker(builder, expected: str) -> None:
            with agent_deps_scope(product_service_builder=builder):
                await asyncio.sleep(0.01)
                self.assertEqual(get_agent_deps().product_service_builder(None), expected)
            self.assertIs(get_agent_deps(), default_deps)

        await asyncio.gather(worker(marker_a, "A"), worker(marker_b, "B"))
        self.assertIs(get_agent_deps(), default_deps)

    async def test_overriding_session_or_product_builder_disables_cache_by_default(self) -> None:
        self.assertTrue(get_agent_deps().use_product_name_cache)
        with agent_deps_scope(session_factory=lambda: None):
            self.assertFalse(get_agent_deps().use_product_name_cache)
        with agent_deps_scope(product_service_builder=lambda _s: None):
            self.assertFalse(get_agent_deps().use_product_name_cache)
        with agent_deps_scope(
            session_factory=lambda: None,
            use_product_name_cache=True,
        ):
            self.assertTrue(get_agent_deps().use_product_name_cache)


if __name__ == "__main__":
    unittest.main()
