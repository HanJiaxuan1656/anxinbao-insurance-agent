"""Offline behavior checks for bounded, non-destructive model input views."""

import json
import unittest

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agents.context_window import (
    ContextBudgetConfigurationError,
    ContextBudgetExceededError,
    build_advisor_messages,
    build_chitchat_messages,
    estimate_context_tokens,
)


def tool_group(group_id, results):
    """Make one complete model call, including every requested tool result."""
    calls = [
        {
            "name": name,
            "args": {},
            "id": f"{group_id}-call-{index}",
        }
        for index, (name, _content, _status) in enumerate(results)
    ]
    return [
        AIMessage(content="", tool_calls=calls, id=f"{group_id}-ai"),
        *[
            ToolMessage(
                content=content,
                name=name,
                tool_call_id=calls[index]["id"],
                status=status,
                id=f"{group_id}-result-{index}",
            )
            for index, (name, content, status) in enumerate(results)
        ],
    ]


def message_ids(messages):
    return [message.id for message in messages]


def snapshot(messages):
    return [message.model_dump(mode="json") for message in messages]


class AdvisorContextWindowEdgesTests(unittest.TestCase):
    def test_candidates_from_one_task_survive_parallel_and_sequential_queries(self):
        for parallel in (True, False):
            with self.subTest(parallel=parallel):
                old = tool_group("obsolete", [("query_candidate_products", '[{"id": 9}]', "success")])
                medical = ("query_candidate_products", '[{"id": 11, "name": "医疗第一款"}]', "success")
                critical = ("query_candidate_products", '[{"id": 22, "name": "重疾第一款"}]', "success")
                latest = tool_group("latest", [medical, critical]) if parallel else [
                    *tool_group("medical", [medical]), *tool_group("critical", [critical]),
                ]
                messages = [
                    HumanMessage("旧的查询"), *old,
                    HumanMessage("分别查询医疗险和重疾险"), *latest,
                    AIMessage("已查好两类候选。"), HumanMessage("用刚才医疗第一款"),
                ]
                before = snapshot(messages)
                selected = build_advisor_messages(
                    messages, max_tokens=100_000, recent_tool_turns=1,
                )
                tool_texts = [m.content for m in selected if isinstance(m, ToolMessage)]
                self.assertEqual(tool_texts, [medical[1], critical[1]])
                self.assert_complete_tool_groups(selected)
                self.assertEqual(snapshot(messages), before)

    def assert_complete_tool_groups(self, messages):
        """Check the provider protocol, rather than the pruning implementation."""
        pending = set()
        for message in messages:
            if isinstance(message, ToolMessage):
                self.assertIn(message.tool_call_id, pending)
                pending.remove(message.tool_call_id)
            else:
                self.assertFalse(pending, "A tool call lost one of its results")
                if isinstance(message, AIMessage):
                    pending = {call["id"] for call in message.tool_calls}
        self.assertFalse(pending, "The input ends with unanswered tool calls")

    def test_latest_successful_profile_is_preserved_with_a_valid_tool_protocol(self):
        old_profile = tool_group(
            "old-profile",
            [("find_personal_profile", '{"has_profile": true, "age": 20}', "success")],
        )
        latest_profile = tool_group(
            "latest-profile",
            [
                ("find_personal_profile", '{"has_profile": true, "age": 21}', "success"),
                ("find_insurance_plan", '[{"id": 8}]', "success"),
            ],
        )
        first = HumanMessage("Read my saved profile", id="human-1")
        second = HumanMessage("My profile has changed; read it again", id="human-2")
        current = HumanMessage("Recommend a plan for me", id="human-3")
        messages = [first, *old_profile, second, *latest_profile, current]
        before = snapshot(messages)
        expected = [first, second, *latest_profile, current]

        selected = build_advisor_messages(
            messages, max_tokens=estimate_context_tokens(expected), recent_tool_turns=1,
        )

        self.assertIn(latest_profile[1].id, message_ids(selected))
        self.assertNotIn(old_profile[1].id, message_ids(selected))
        self.assertEqual(
            [message.id for message in selected if isinstance(message, HumanMessage)],
            [first.id, second.id, current.id],
        )
        self.assertLessEqual(estimate_context_tokens(selected), estimate_context_tokens(expected))
        self.assert_complete_tool_groups(selected)
        self.assertEqual(snapshot(messages), before)

    def test_old_mixed_group_can_keep_profile_without_pinning_large_clause(self):
        mixed = tool_group(
            "profile-with-clause",
            [
                ("find_personal_profile", '{"has_profile": true, "budget": 3000}', "success"),
                ("query_product_clause", "Old clause evidence " * 400, "success"),
            ],
        )
        first = HumanMessage("Read my profile and this clause", id="human-1")
        reply = AIMessage("I have reviewed the information", id="assistant-1")
        current = HumanMessage("Use my existing budget", id="human-2")
        messages = [first, *mixed, reply, current]
        before = snapshot(messages)
        profile_call = mixed[0].model_copy(deep=True)
        profile_call.tool_calls = [profile_call.tool_calls[0]]
        profile_view = [first, profile_call, mixed[1], reply, current]
        budget = estimate_context_tokens(profile_view)
        self.assertLess(budget, estimate_context_tokens(messages))

        selected = build_advisor_messages(
            messages, max_tokens=budget, recent_tool_turns=1,
        )

        self.assertIn(mixed[1].id, message_ids(selected))
        self.assertNotIn(mixed[2].id, message_ids(selected))
        self.assertEqual(
            [message.id for message in selected if isinstance(message, (HumanMessage, AIMessage))
             and not (isinstance(message, AIMessage) and message.tool_calls)],
            [first.id, reply.id, current.id],
        )
        self.assertLessEqual(estimate_context_tokens(selected), budget)
        self.assert_complete_tool_groups(selected)
        self.assertEqual(snapshot(messages), before)

    def test_successful_empty_profile_remains_visible_after_older_turns_are_pruned(self):
        profile = tool_group(
            "empty-profile",
            [("find_personal_profile", json.dumps({"profiles": [], "has_profile": False}), "success")],
        )
        old_lookup = tool_group(
            "old-lookup", [("query_product_clause", "old product details", "success")],
        )
        first = HumanMessage("Use my saved information", id="human-1")
        second = HumanMessage("Show candidates", id="human-2")
        current = HumanMessage("What information do you still need?", id="human-3")
        messages = [first, *profile, second, *old_lookup, current]
        expected = [first, *profile, second, current]

        selected = build_advisor_messages(
            messages, max_tokens=estimate_context_tokens(expected), recent_tool_turns=1,
        )

        self.assertEqual(message_ids(selected), message_ids(expected))
        selected_profile = next(
            message for message in selected
            if isinstance(message, ToolMessage) and message.name == "find_personal_profile"
        )
        self.assertIs(json.loads(selected_profile.content)["has_profile"], False)
        self.assert_complete_tool_groups(selected)

    def test_later_failed_profile_lookup_does_not_evict_latest_success(self):
        successful = tool_group(
            "successful-profile",
            [("find_personal_profile", '{"has_profile": true, "budget": 3000}', "success")],
        )
        failed = tool_group(
            "failed-profile", [("find_personal_profile", "profile database unavailable", "error")],
        )
        first = HumanMessage("Read my profile", id="human-1")
        second = HumanMessage("Refresh my profile", id="human-2")
        current = HumanMessage("Continue using the information already available", id="human-3")
        messages = [first, *successful, second, *failed, current]
        expected = [first, *successful, second, current]

        selected = build_advisor_messages(
            messages, max_tokens=estimate_context_tokens(expected), recent_tool_turns=1,
        )

        self.assertEqual(message_ids(selected), message_ids(expected))
        self.assert_complete_tool_groups(selected)

    def test_latest_ordered_candidates_and_saved_plan_survive_later_dialogue(self):
        previous = tool_group(
            "previous-selections",
            [
                ("query_candidate_products", json.dumps([
                    {"id": 101, "name": "Old first product"},
                    {"id": 102, "name": "Old second product"},
                ]), "success"),
                ("find_insurance_plan", json.dumps([
                    {"id": 501, "name": "Old plan"},
                ]), "success"),
            ],
        )
        latest_candidates = tool_group(
            "latest-candidates",
            [
                ("query_candidate_products", json.dumps([
                    {"id": 201, "name": "Current first product"},
                    {"id": 202, "name": "Current second product"},
                ]), "success"),
                ("query_product_clause", "Old retrieved clause evidence " * 400, "success"),
            ],
        )
        latest_plan = tool_group(
            "latest-plan",
            [("find_insurance_plan", json.dumps([
                {"id": 601, "name": "Current saved family plan"},
            ]), "success")],
        )
        first = HumanMessage("Show me products and my saved plan", id="human-1")
        second = HumanMessage("Refresh candidates for my new budget", id="human-2")
        third = HumanMessage("Read my updated saved plan too", id="human-3")
        fourth = HumanMessage("Does the waiting period matter?", id="human-4")
        explanation = AIMessage("It is one of the terms to compare", id="assistant-4")
        current = HumanMessage("Choose the second product and update that plan", id="human-5")
        messages = [
            first, *previous, second, *latest_candidates, third, *latest_plan,
            fourth, explanation, current,
        ]
        before = snapshot(messages)
        candidate_call = latest_candidates[0].model_copy(deep=True)
        candidate_call.tool_calls = [candidate_call.tool_calls[0]]
        needed = [
            first, second, candidate_call, latest_candidates[1], third, *latest_plan,
            fourth, explanation, current,
        ]
        budget = estimate_context_tokens(needed)

        selected = build_advisor_messages(
            messages, max_tokens=budget, recent_tool_turns=1,
        )

        self.assertIn(latest_candidates[1].id, message_ids(selected))
        self.assertIn(latest_plan[1].id, message_ids(selected))
        self.assertNotIn(previous[1].id, message_ids(selected))
        self.assertNotIn(previous[2].id, message_ids(selected))
        self.assertNotIn(latest_candidates[2].id, message_ids(selected))
        candidates = next(message for message in selected if message.id == latest_candidates[1].id)
        plan = next(message for message in selected if message.id == latest_plan[1].id)
        self.assertEqual(json.loads(candidates.content)[1], {"id": 202, "name": "Current second product"})
        self.assertEqual(json.loads(plan.content)[0]["id"], 601)
        self.assertEqual(
            [message.id for message in selected if isinstance(message, (HumanMessage, AIMessage))
             and not (isinstance(message, AIMessage) and message.tool_calls)],
            [first.id, second.id, third.id, fourth.id, explanation.id, current.id],
        )
        self.assertLessEqual(estimate_context_tokens(selected), budget)
        self.assert_complete_tool_groups(selected)
        self.assertEqual(snapshot(messages), before)

    def test_current_multi_tool_group_is_preserved_at_the_input_budget(self):
        messages = [
            HumanMessage("Compare the candidates against the clauses", id="current-human"),
            *tool_group(
                "current-tools",
                [
                    ("find_personal_profile", '{"has_profile": true, "budget": 3000}', "success"),
                    ("query_product_clause", "clause evidence " * 40, "success"),
                ],
            ),
        ]
        before = snapshot(messages)
        system = SystemMessage("Use only the returned evidence")
        budget = estimate_context_tokens(messages, system_message=system)

        selected = build_advisor_messages(
            messages, system_message=system, max_tokens=budget, recent_tool_turns=1,
        )

        self.assertEqual(snapshot(selected), before)
        self.assertEqual(snapshot(messages), before)
        self.assert_complete_tool_groups(selected)

    def test_oversized_current_tool_group_fails_without_truncating_state(self):
        messages = [
            HumanMessage("Read this evidence", id="current-human"),
            *tool_group(
                "current-tools",
                [
                    ("find_personal_profile", '{"has_profile": true, "budget": 3000}', "success"),
                    ("query_product_clause", "clauses " * 40, "success"),
                ],
            ),
        ]
        before = snapshot(messages)
        system = SystemMessage("Insurance advisor")
        budget = estimate_context_tokens(messages, system_message=system) - 1
        self.assertGreater(budget, estimate_context_tokens([], system_message=system))

        with self.assertRaises(ContextBudgetExceededError):
            build_advisor_messages(messages, system_message=system, max_tokens=budget)

        self.assertEqual(snapshot(messages), before)

    def test_old_multi_tool_group_is_removed_whole_without_losing_dialogue(self):
        old_tools = tool_group(
            "old-tools",
            [
                ("query_candidate_products", "candidate results " * 60, "success"),
                ("query_product_clause", "old clause results " * 60, "success"),
            ],
        )
        first = HumanMessage("My annual budget is 3000", id="human-1")
        reply = AIMessage("I will keep that budget in mind", id="assistant-1")
        current = HumanMessage("Add critical illness cover", id="human-2")
        current_tools = tool_group(
            "current-tools", [("query_candidate_products", "new candidates", "success")],
        )
        messages = [first, *old_tools, reply, current, *current_tools]
        before = snapshot(messages)
        expected = [first, reply, current, *current_tools]

        selected = build_advisor_messages(
            messages, max_tokens=estimate_context_tokens(expected), recent_tool_turns=20,
        )

        self.assertEqual(message_ids(selected), message_ids(expected))
        self.assertEqual(snapshot(messages), before)
        self.assert_complete_tool_groups(selected)

    def test_dialogue_alone_over_budget_is_not_silently_dropped(self):
        messages = [
            HumanMessage("My budget and insured person's details " * 10, id="human-1"),
            AIMessage("Please confirm these details " * 10, id="assistant-1"),
            HumanMessage("Keep the same details", id="human-2"),
        ]
        before = snapshot(messages)
        system = SystemMessage("Insurance advisor")
        budget = estimate_context_tokens(messages, system_message=system) - 1

        with self.assertRaises(ContextBudgetExceededError):
            build_advisor_messages(messages, system_message=system, max_tokens=budget)

        self.assertEqual(snapshot(messages), before)


class ChitchatContextWindowEdgesTests(unittest.TestCase):
    def test_plain_text_copies_filter_tool_protocol_without_mutating_originals(self):
        human = HumanMessage(
            content=[
                {"type": "text", "text": "Hello"},
                {"type": "image_url", "image_url": {"url": "https://example.invalid/image.png"}},
            ],
            additional_kwargs={"source": "chat"},
            id="human-1",
        )
        tools = tool_group("lookup", [("query_product_clause", "private tool evidence", "success")])
        tools[0].content = "I will look that up"
        reply = AIMessage(
            content=[
                {"type": "text", "text": "Hello there"},
                {"type": "reasoning", "reasoning": "internal reasoning"},
            ],
            id="assistant-1",
        )
        current = HumanMessage("Thanks", id="human-2")
        messages = [human, *tools, reply, current]
        before = snapshot(messages)
        system = SystemMessage("Reply briefly")
        expected = [
            HumanMessage("Hello", id=human.id, additional_kwargs={"source": "chat"}),
            AIMessage("Hello there", id=reply.id),
            HumanMessage("Thanks", id=current.id),
        ]

        selected = build_chitchat_messages(
            messages, system_message=system,
            max_tokens=estimate_context_tokens(expected, system_message=system), max_turns=2,
        )

        self.assertEqual(snapshot(selected), snapshot(expected))
        self.assertTrue(all(isinstance(message.content, str) for message in selected))
        self.assertEqual(snapshot(messages), before)
        self.assertIsNot(selected[0], human)
        self.assertIsNot(selected[1], reply)

    def test_turn_limit_keeps_whole_recent_dialogue_turns(self):
        messages = [
            HumanMessage("Old question", id="human-1"),
            AIMessage("Old answer", id="assistant-1"),
            HumanMessage("Recent question", id="human-2"),
            AIMessage("Recent answer", id="assistant-2"),
            HumanMessage("Current question", id="human-3"),
        ]
        system = SystemMessage("Brief chat")
        expected = messages[2:]

        selected = build_chitchat_messages(
            messages, system_message=system,
            max_tokens=estimate_context_tokens(messages, system_message=system), max_turns=2,
        )

        self.assertEqual(message_ids(selected), message_ids(expected))


class ContextTokenBudgetEdgesTests(unittest.TestCase):
    def test_estimate_includes_system_prompt_and_tool_schema(self):
        messages = [HumanMessage("Hello")]
        system = SystemMessage("System instructions " * 20)
        tools = [{
            "type": "function",
            "function": {
                "name": "read_profile",
                "description": "Read the saved profile for the current user. " * 20,
                "parameters": {"type": "object", "properties": {}},
            },
        }]

        dialogue_only = estimate_context_tokens(messages)
        with_system = estimate_context_tokens(messages, system_message=system)
        complete = estimate_context_tokens(messages, system_message=system, tools=tools)

        self.assertGreater(with_system, dialogue_only)
        self.assertGreater(complete, with_system)

    def test_system_prompt_alone_cannot_be_hidden_outside_chitchat_budget(self):
        system = SystemMessage("Fixed system instructions " * 20)
        fixed_cost = estimate_context_tokens([], system_message=system)

        with self.assertRaises(ContextBudgetConfigurationError):
            build_chitchat_messages(
                [HumanMessage("Hello")], system_message=system,
                max_tokens=fixed_cost - 1, max_turns=2,
            )

    def test_tool_definitions_alone_cannot_be_hidden_outside_advisor_budget(self):
        system = SystemMessage("Advisor")
        tools = [{
            "type": "function",
            "function": {
                "name": "query_product_clause",
                "description": "Return evidence for the selected insurance product. " * 30,
                "parameters": {"type": "object", "properties": {}},
            },
        }]
        fixed_cost = estimate_context_tokens([], system_message=system, tools=tools)
        self.assertGreater(fixed_cost - 1, estimate_context_tokens([], system_message=system))

        with self.assertRaises(ContextBudgetConfigurationError):
            build_advisor_messages(
                [HumanMessage("Hello")], system_message=system, tools=tools,
                max_tokens=fixed_cost - 1,
            )


if __name__ == "__main__":
    unittest.main()
