"""Research handoffs retain historical choices without replaying old evidence."""

import json
import unittest

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agents.context_window import (
    ContextBudgetExceededError, build_advisor_messages, estimate_context_tokens,
)


PRODUCTS = [
    {"id": 11, "name": "医疗第一款", "category": "medical"},
    {"id": 22, "name": "医疗第二款", "category": "medical"},
]


def research_call(call_id, *, purpose="recommendation"):
    return {"name": "research_products", "id": call_id, "args": {"request": {
        "requirements": "比较医疗保障", "purpose": purpose, "categories": ["medical"],
    }}}


def research_result(call_id, *, status="ready", products=None, tool_status="success"):
    products = PRODUCTS if products is None else products
    return ToolMessage(
        json.dumps({
            "status": status, "case_version": "case-v1",
            "evidence_bundle": {
                "case_version": "case-v1", "evidence_version": f"evidence-{call_id}",
                "products": [dict(product, description="EXTRA_PRODUCT_DETAILS" * 100) for product in products],
                "sources": {"ref-101": {"product_id": 11, "content": "OLD_SOURCE_BODY" * 3000}},
                "result": {
                    "status": status, "summary": "OLD_RESEARCH_SUMMARY" * 300,
                    "findings": [{"product_id": 11, "statement": "OLD_FINDING_BODY" * 300, "source_ids": ["ref-101"]}],
                },
            },
        }, ensure_ascii=False),
        id=f"result-{call_id}", tool_call_id=call_id, status=tool_status,
        response_metadata={"original": True},
    )


def research_group(call_id, **kwargs):
    purpose = kwargs.pop("purpose", "recommendation")
    return [AIMessage("", id=f"ai-{call_id}", tool_calls=[research_call(call_id, purpose=purpose)]), research_result(call_id, **kwargs)]


def serialized(messages):
    return [message.model_dump(mode="json") for message in messages]


class ResearchContextTests(unittest.TestCase):
    def assert_tool_protocol(self, messages):
        pending = set()
        for message in messages:
            if isinstance(message, ToolMessage):
                self.assertIn(message.tool_call_id, pending)
                pending.remove(message.tool_call_id)
            else:
                self.assertFalse(pending)
                if isinstance(message, AIMessage):
                    pending = {call["id"] for call in message.tool_calls}
        self.assertFalse(pending)

    def test_old_recommendation_keeps_ordered_candidates_as_a_small_historical_snapshot(self):
        original = research_group("recommendation")
        messages = [HumanMessage("比较医疗险"), *original, AIMessage("已整理两款候选"),
                    HumanMessage("先聊一会"), AIMessage("好的"), HumanMessage("继续用刚才第二款")]
        before = serialized(messages)
        selected = build_advisor_messages(messages, max_tokens=3000, recent_tool_turns=1)
        results = [message for message in selected if isinstance(message, ToolMessage)]
        self.assertEqual([message.tool_call_id for message in results], ["recommendation"])
        snapshot = json.loads(results[0].text)
        self.assertEqual(snapshot["products"], PRODUCTS)
        self.assertTrue(snapshot["historical_only"])
        self.assertEqual(snapshot["historical_versions"], {"case_version": "case-v1", "evidence_version": "evidence-recommendation"})
        self.assertIn("历史候选快照", snapshot["instruction"])
        self.assertIn("本轮", snapshot["instruction"])
        self.assertIn("research_products", snapshot["instruction"])
        self.assertNotIn("OLD_SOURCE_BODY", results[0].text)
        self.assertNotIn("OLD_FINDING_BODY", results[0].text)
        self.assertNotIn("OLD_RESEARCH_SUMMARY", results[0].text)
        self.assertNotIn("EXTRA_PRODUCT_DETAILS", results[0].text)
        self.assertEqual(results[0].id, original[1].id)
        self.assertEqual(results[0].response_metadata, original[1].response_metadata)
        self.assertIsNot(results[0], original[1])
        self.assertLessEqual(estimate_context_tokens(selected), 3000)
        self.assert_tool_protocol(selected)
        self.assertEqual(serialized(messages), before)

    def test_later_question_does_not_replace_the_recommendation_candidate_snapshot(self):
        messages = [HumanMessage("给我推荐医疗险"), *research_group("recommendation"),
                    HumanMessage("等待期是什么意思"), *research_group("question", purpose="question"),
                    HumanMessage("用之前推荐的第一款")]
        selected = build_advisor_messages(messages, max_tokens=3000, recent_tool_turns=1)
        self.assertEqual([message.tool_call_id for message in selected if isinstance(message, ToolMessage)], ["recommendation"])
        self.assert_tool_protocol(selected)

    def test_new_unsuccessful_or_empty_research_cannot_evict_previous_candidates(self):
        for kwargs in ({"status": "needs_info"}, {"status": "evidence_gap"}, {"products": []}, {"tool_status": "error"}):
            with self.subTest(kwargs=kwargs):
                messages = [HumanMessage("比较医疗险"), *research_group("valid"),
                            HumanMessage("再查查"), *research_group("not-ready", **kwargs),
                            HumanMessage("先用之前第二款")]
                selected = build_advisor_messages(messages, max_tokens=3000, recent_tool_turns=1)
                self.assertEqual([message.tool_call_id for message in selected if isinstance(message, ToolMessage)], ["valid"])
                self.assert_tool_protocol(selected)

    def test_research_and_legacy_queries_share_the_latest_candidate_turn(self):
        for parallel in (True, False):
            with self.subTest(parallel=parallel):
                legacy_call = {"name": "query_candidate_products", "id": "legacy", "args": {"categories": ["critical_illness"]}}
                legacy_result = ToolMessage('[{"id":33,"name":"重疾第一款","category":"critical_illness"}]', tool_call_id="legacy")
                research = research_group("current")
                group = [AIMessage("", tool_calls=[research_call("current"), legacy_call]), research[1], legacy_result] if parallel else [*research, AIMessage("", tool_calls=[legacy_call]), legacy_result]
                messages = [HumanMessage("旧一轮产品"), *research_group("obsolete"), HumanMessage("医疗和重疾分别比较"), *group, HumanMessage("用医疗第二款和重疾第一款")]
                before = serialized(messages)
                selected = build_advisor_messages(messages, max_tokens=4000, recent_tool_turns=1)
                self.assertEqual([message.tool_call_id for message in selected if isinstance(message, ToolMessage)], ["current", "legacy"])
                self.assert_tool_protocol(selected)
                self.assertEqual(serialized(messages), before)

    def test_new_candidate_turn_replaces_older_research_or_legacy_candidates(self):
        legacy = [AIMessage("", tool_calls=[{"name": "query_candidate_products", "id": "legacy", "args": {}}]), ToolMessage('[{"id":33}]', tool_call_id="legacy")]
        for research_is_new in (True, False):
            with self.subTest(research_is_new=research_is_new):
                old, new = (legacy, research_group("research")) if research_is_new else (research_group("research"), legacy)
                messages = [HumanMessage("旧候选"), *old, HumanMessage("按新需求重新查"), *new, HumanMessage("用最新第一款")]
                selected = build_advisor_messages(messages, max_tokens=3000, recent_tool_turns=1)
                self.assertEqual([message.tool_call_id for message in selected if isinstance(message, ToolMessage)], ["research" if research_is_new else "legacy"])
                self.assert_tool_protocol(selected)

    def test_mixed_historical_group_retains_only_the_recommendation_call_and_snapshot(self):
        calls = [research_call("recommendation"), research_call("question", purpose="question"), {"name": "query_product_clause", "id": "clause", "args": {"product_id": 11}}]
        messages = [HumanMessage("比较产品并查条款"), AIMessage("", tool_calls=calls), research_result("recommendation"), research_result("question"), ToolMessage("旧条款" * 5000, tool_call_id="clause"), HumanMessage("继续选第二款")]
        before = serialized(messages)
        selected = build_advisor_messages(messages, max_tokens=3000, recent_tool_turns=1)
        assistants = [message for message in selected if isinstance(message, AIMessage)]
        self.assertEqual(len(assistants), 1)
        ai = assistants[0]
        self.assertEqual([call["id"] for call in ai.tool_calls], ["recommendation"])
        self.assertEqual([message.tool_call_id for message in selected if isinstance(message, ToolMessage)], ["recommendation"])
        self.assert_tool_protocol(selected)
        self.assertEqual(serialized(messages), before)

    def test_current_research_and_internal_retry_keep_complete_original_evidence(self):
        messages = [HumanMessage("推荐医疗险"), *research_group("current"), HumanMessage("继续处理当前任务", additional_kwargs={"context_internal": True})]
        before = serialized(messages)
        selected = build_advisor_messages(messages, max_tokens=200_000, recent_tool_turns=1)
        self.assertEqual(serialized(selected), before)
        self.assertIs(selected[2], messages[2])
        self.assertEqual(serialized(messages), before)

    def test_candidate_snapshot_cannot_be_discarded_to_hide_an_overflow(self):
        products = [{"id": index + 1, "name": "产品名称" * 30, "category": "medical"} for index in range(24)]
        messages = [HumanMessage("比较医疗险"), *research_group("large-candidates", products=products), HumanMessage("继续第一款")]
        with self.assertRaises(ContextBudgetExceededError):
            build_advisor_messages(messages, max_tokens=500, recent_tool_turns=1)

    def test_handoff_can_drop_advisor_research_without_pinning_its_candidates(self):
        messages = [HumanMessage("先比较产品"), *research_group("old"), HumanMessage("转人工")]
        selected = build_advisor_messages(messages, max_tokens=1000, recent_tool_turns=1, preserve_profile=False, preserve_selections=False)
        self.assertFalse(any(isinstance(message, ToolMessage) for message in selected))


if __name__ == "__main__":
    unittest.main()
