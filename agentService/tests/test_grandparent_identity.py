"""Regression for the grandparent / subjectless follow-up deadlock.

Reproduces the real conversation: "我为我奶奶买保险" followed by an
unlabelled turn "79，年预算3000内，身体健康，有一些老毛病，腿痛什么的。"
with other subjects already present in the ledger.
"""
import json
import unittest
from decimal import Decimal
from types import SimpleNamespace

from app.agents.collaboration_tools import NO_EVIDENCE_INSTRUCTION, result
from app.agents.facts import (
    FactUpdate, _label_role, _quoted_roles, apply_fact_updates, confirmed_budget,
)


def update(value, quote, *, field="annual_budget", subject="grandmother",
           label="奶奶"):
    return FactUpdate(
        subject_id=subject, subject_label=label, field=field, value=value,
        source_quote=quote, confirmed=True,
    )


FIRST = "你好，我为我奶奶买保险"
FOLLOW_UP = "79，年预算3000内，身体健康，有一些老毛病，腿痛什么的。"


class GrandparentIdentityTests(unittest.TestCase):
    def test_grandparent_labels_are_distinct_roles(self):
        self.assertEqual(_label_role("奶奶"), "grandmother")
        self.assertEqual(_label_role("外婆"), "grandmother")
        self.assertEqual(_label_role("爷爷"), "grandfather")
        # "我奶奶" is possessive, not the purchaser's own role.
        self.assertEqual(_quoted_roles("我奶奶79岁"), {"grandmother"})

    def test_subjectless_follow_up_registers_against_active_subject(self):
        messages = [FIRST, "我预算3000元", FOLLOW_UP]
        ledger = apply_fact_updates(None, [
            update("3000", "我预算3000元", subject="self", label="我"),
        ], messages)
        ledger = apply_fact_updates(ledger, [
            update("奶奶", "奶奶", field="insured_person"),
            update("79", "79", field="age"),
            update("3000", "年预算3000内"),
            update("身体健康，有一些老毛病，腿痛什么的",
                   "身体健康，有一些老毛病，腿痛什么的", field="health_notes"),
        ], messages, active_subject_id="grandmother")
        self.assertEqual(confirmed_budget(ledger, "grandmother"), Decimal("3000"))
        self.assertEqual(confirmed_budget(ledger, "self"), Decimal("3000"))
        own = [record for record in ledger.records
               if record.subject_id == "grandmother"]
        self.assertEqual(sorted(record.field for record in own),
                         ["age", "annual_budget", "health_notes", "insured_person"])
        self.assertTrue(all(record.source_turn == 2 for record in own
                            if record.field != "insured_person"))

    def test_subjectless_follow_up_still_needs_an_active_subject(self):
        messages = [FIRST, "我预算3000元", FOLLOW_UP]
        ledger = apply_fact_updates(None, [
            update("3000", "我预算3000元", subject="self", label="我"),
            update("奶奶", "奶奶", field="insured_person"),
        ], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [update("79", "79", field="age")], messages)

    def test_wrong_active_subject_is_still_rejected(self):
        messages = [FIRST, "我预算3000元", FOLLOW_UP]
        ledger = apply_fact_updates(None, [
            update("3000", "我预算3000元", subject="self", label="我"),
            update("奶奶", "奶奶", field="insured_person"),
        ], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [update("79", "79", field="age")],
                               messages, active_subject_id="self")

    def test_other_person_in_the_turn_blocks_inheritance(self):
        messages = [FIRST, "妈妈年预算5000元", "79，年预算3000内，妈妈也要配一份。"]
        ledger = apply_fact_updates(None, [
            update("5000", "妈妈年预算5000元", subject="mother", label="妈妈"),
            update("奶奶", "奶奶", field="insured_person"),
        ], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [update("3000", "年预算3000内")],
                               messages, active_subject_id="grandmother")

    def test_budget_scope_field_is_accepted(self):
        messages = [FIRST, "3000元是所有产品的总预算"]
        ledger = apply_fact_updates(None, [
            update("奶奶", "奶奶", field="insured_person"),
        ], messages)
        ledger = apply_fact_updates(ledger, [
            update("所有产品", "3000元是所有产品的总预算", field="budget_scope"),
        ], messages, active_subject_id="grandmother")
        self.assertIn("budget_scope", [record.field for record in ledger.records])


class NoEvidenceGuardTests(unittest.TestCase):
    def test_guard_injects_a_blocking_instruction(self):
        runtime = SimpleNamespace(tool_call_id="call-1")
        guarded = result(runtime, {"status": "STOP"}, guard=True)
        payload = json.loads(guarded.update["messages"][0].content)
        self.assertIn("instruction", payload)
        for phrase in ("投保年龄上限", "保费是否足够", "基于常识", "转人工"):
            self.assertIn(phrase, payload["instruction"])
        self.assertIn("投保年龄上限", NO_EVIDENCE_INSTRUCTION)

    def test_unguarded_result_has_no_instruction(self):
        runtime = SimpleNamespace(tool_call_id="call-2")
        plain = result(runtime, {"status": "RETURN"})
        payload = json.loads(plain.update["messages"][0].content)
        self.assertNotIn("instruction", payload)


if __name__ == "__main__":
    unittest.main()
