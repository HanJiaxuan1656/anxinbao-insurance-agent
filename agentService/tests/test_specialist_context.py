"""Offline coverage for specialist budgets and the reviewer input projection."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app.agents.collaboration_tools import review_task_view
from app.agents.specialists import specialist_budget
from app.core.config import settings


def llm(**overrides):
    return SimpleNamespace(**{**settings.llm.model_dump(), **overrides})


class SpecialistBudgetTests(unittest.TestCase):
    def test_unset_override_falls_back_to_advisor_budget(self):
        with patch.object(settings, "llm", llm(
                advisor_context_tokens=300000,
                researcher_context_tokens=None, reviewer_context_tokens=None)):
            self.assertEqual(specialist_budget("researcher"), 300000)
            self.assertEqual(specialist_budget("reviewer"), 300000)

    def test_roles_can_be_tuned_independently(self):
        with patch.object(settings, "llm", llm(
                advisor_context_tokens=32768,
                researcher_context_tokens=65536, reviewer_context_tokens=98304)):
            self.assertEqual(specialist_budget("researcher"), 65536)
            self.assertEqual(specialist_budget("reviewer"), 98304)


class ReviewTaskViewTests(unittest.TestCase):
    def setUp(self):
        self.case = {
            "user_messages": ["我想买医疗险"],
            "dialogue": [{"role": "user", "content": "我想买医疗险"}],
            "facts": {"records": []},
        }
        self.evidence = {
            "products": [{"id": 1}, {"id": 2}, {"id": 3}],
            "sources": {
                "ref-1": {"product_id": 1, "content": "A" * 500},
                "ref-2": {"product_id": 2, "content": "B" * 500},
                "ref-3": {"product_id": 2, "content": "C" * 500},
                "ref-4": {"product_id": 3, "content": "D" * 500},
            },
            "result": {"findings": []},
        }
        self.proposal = {"evidence_refs": [
            {"product_id": 2, "source_ids": ["ref-2"], "claim_ids": ["claim-1"]},
        ]}

    def test_view_keeps_only_selected_product_and_its_sources(self):
        view = review_task_view(self.case, self.evidence, self.proposal)
        self.assertEqual([p["id"] for p in view["evidence"]["products"]], [2])
        self.assertEqual(set(view["evidence"]["sources"]), {"ref-2", "ref-3"})
        self.assertNotIn("dialogue", view["case"])
        self.assertEqual(view["case"]["user_messages"], ["我想买医疗险"])

    def test_parent_state_is_not_mutated(self):
        review_task_view(self.case, self.evidence, self.proposal)
        self.assertEqual(len(self.evidence["products"]), 3)
        self.assertEqual(len(self.evidence["sources"]), 4)
        self.assertIn("dialogue", self.case)
        self.assertEqual(self.proposal["evidence_refs"][0]["product_id"], 2)

    def test_empty_selection_keeps_full_evidence(self):
        view = review_task_view(self.case, self.evidence, {"evidence_refs": []})
        self.assertEqual(len(view["evidence"]["sources"]), 4)
        self.assertEqual(len(view["evidence"]["products"]), 3)
        self.assertNotIn("dialogue", view["case"])

    def test_malformed_refs_do_not_erase_evidence(self):
        view = review_task_view(self.case, self.evidence,
                                {"evidence_refs": [{"product_id": "oops"}]})
        self.assertEqual(len(view["evidence"]["sources"]), 4)


if __name__ == "__main__":
    unittest.main()
