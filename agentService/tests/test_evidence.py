import unittest
from unittest.mock import patch
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from app.agents.evidence import guarded, capabilities, filter_tools, UNAVAILABLE, NO_MATCH
from app.agents.tools import query_product_clause, list_my_policies


class EvidenceTests(unittest.TestCase):
    def test_degraded_mixed_query(self):
        messages = [HumanMessage("查保单，牙科能报销吗"), ToolMessage(
            name="list_my_policies", tool_call_id="p", content='[{"policy_number":"P12","status":"active"}]')]
        with patch.object(capabilities, "retrieval", False):
            self.assertEqual(filter_tools([list_my_policies, query_product_clause]), [list_my_policies])
            text = guarded(messages, AIMessage("当然能报销")).text
            self.assertIn("P12", text)
            self.assertIn(UNAVAILABLE, text)
            self.assertNotIn("当然", text)

    def test_reject_stale_wrong_product_and_empty(self):
        question = HumanMessage("等待期多久")
        call = AIMessage("", tool_calls=[dict(name="query_product_clause", id="a", args={"product_id": 1})])
        answer = AIMessage("等待期90天[ref-001]")
        def tool(content):
            return ToolMessage(content=content, name="query_product_clause", tool_call_id="a")
        valid = tool('{"ref-001":{"product_id":1,"content":"90天"}}')
        self.assertIs(guarded([question, call, valid], answer), answer)
        for turn in ([question, call, valid, question], [question, call, tool(NO_MATCH)],
                     [question, call, tool(valid.text.replace(":1,", ":2,"))],
                     [question, call, tool(UNAVAILABLE)]):
            self.assertNotIn("90天", guarded(turn, answer).text)
