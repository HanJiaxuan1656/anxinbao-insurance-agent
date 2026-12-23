import json
import unittest
from unittest.mock import patch
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from app.agents.evidence import guarded, capabilities, filter_tools, UNAVAILABLE, NO_MATCH
from app.agents.tools import query_product_clause, list_my_policies


class EvidenceTests(unittest.TestCase):
    def test_medical_amounts_are_bound_to_their_benefit_and_local_references(self):
        sources = {
            "ref-001": {"product_id": 16, "content": "年度一般医疗保险金额为 300 万元。"},
            "ref-002": {"product_id": 16, "content": "年度重大疾病医疗保险金额为 600 万元。"},
            "ref-003": {"product_id": 16, "content": "扣除免赔额1万元，年度给付限额为300万元。",
                        "section_path": ["第三条 一般医疗保险金"]},
        }
        turn = [HumanMessage("一般住院和重疾医疗保障额度分别是多少？"),
                AIMessage("", tool_calls=[dict(name="query_product_clause", id="a", args={"product_id": 16})]),
                ToolMessage(json.dumps(sources), name="query_product_clause", tool_call_id="a")]
        good = (
            "**一般住院医疗额度**：年度最高 300 万元[ref-001]。重大疾病医疗额度600万元[ref-002]。",
            "一般医疗3,000,000元，重疾医疗600万[ref-001][ref-002]。",
            "一般医疗和重疾医疗保额分别为300万元、600万元[ref-001][ref-002]。",
            "一般医疗年度给付限额为300万元，免赔额10,000元。[ref-003]",
            "**一般医疗保险金**：年度保额300万[ref-001]。重疾医疗保险金：年度保额600万[ref-002]。",
        )
        bad = (
            good[0].replace("300", "600").replace("额度600", "额度300"),
            "一般医疗600万元、重疾医疗300万元[ref-001][ref-002]",
            "一般医疗和重疾医疗保额分别为600万元、300万元[ref-001][ref-002]。",
            "一般医疗300万元[ref-002]。重大疾病医疗600万元[ref-001]",
            "一般医疗200万[ref-001]。",
            "**一般医疗保险金**：年度保额600万[ref-001]。重疾医疗保险金：年度保额300万[ref-002]。",
            "免赔额300万元[ref-003]。",
            "一般医疗300万[ref-001]，重大疾病医疗300万。",
        )
        for text in good:
            with self.subTest(text=text):
                self.assertEqual(guarded(turn, AIMessage(text)).text, text)
        for text in bad:
            with self.subTest(text=text):
                self.assertIn("无法核实", guarded(turn, AIMessage(text)).text)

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

    def test_allow_generic_concept_question_but_guard_specific_product(self):
        concept = HumanMessage("免赔额是什么意思？")
        answer = AIMessage("免赔额是指保险公司不予赔付、需由被保人自行承担的起付线。")
        with patch.object(capabilities, "retrieval", True):
            self.assertIs(guarded([concept], answer), answer)
            specific = HumanMessage("《星相守2号》免赔额是什么意思？")
            self.assertIn("缺少可核实", guarded([specific], answer).text)
            with_lookup = [
                concept,
                AIMessage("", tool_calls=[dict(name="resolve_product_by_name", id="r1", args={"name": "星相守"})]),
            ]
            self.assertIn("缺少可核实", guarded(with_lookup, answer).text)
        with patch.object(capabilities, "retrieval", False):
            # 纯概念科普无需检索条款，检索降级时也应放行；混查保单的具体报销问题仍拦截。
            self.assertIs(guarded([concept], answer), answer)
            specific = HumanMessage("《星相守2号》免赔额是什么意思？")
            self.assertIn(UNAVAILABLE, guarded([specific], answer).text)

    def test_partial_citation_in_multi_product_comparison_preserves_answer(self):
        question = HumanMessage("对比这两款产品的等待期")
        call1 = AIMessage("", tool_calls=[dict(name="query_product_clause", id="a1", args={"product_id": 1})])
        call2 = AIMessage("", tool_calls=[dict(name="query_product_clause", id="a2", args={"product_id": 2})])
        tool1 = ToolMessage(
            content='{"ref-001":{"product_id":1,"clause_name":"产品A条款.pdf","content":"90天"}}',
            name="query_product_clause",
            tool_call_id="a1",
        )
        tool2 = ToolMessage(
            content='{"ref-002":{"product_id":2,"clause_name":"产品B条款.md","content":"180天"}}',
            name="query_product_clause",
            tool_call_id="a2",
        )
        answer = AIMessage("第一款产品等待期为90天[ref-001]。")
        result = guarded([question, call1, tool1, call2, tool2], answer).text
        self.assertIn("90天[ref-001]", result)
        self.assertIn("《产品B条款》", result)
        self.assertNotIn("产品 2", result)
