"""The production specialist configuration must finish bounded product research."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool

from app.agents import specialists
from app.agents.collaboration import build_user_case, collect_evidence
from app.agents.collaboration_tools import internal_config
from app.agents.contracts import ResearchRequest, ResearchResult
from app.agents.schemas import InsuranceAgentContext
from tests.test_specialist_agents import RecordingModel, output_message, specialist_settings
from tests.collaboration_fixtures import fixture_clause_chunk
from app.agents.evidence import source_snapshot


class SpecialistRecursionTests(unittest.IsolatedAsyncioTestCase):
    async def test_eight_products_can_finish_research_with_the_production_run_config(self):
        products = [
            {"id": index, "name": f"医疗险{index}", "category": "medical"}
            for index in range(1, 9)
        ]

        @tool("query_candidate_products")
        def candidate_reader(categories: list[str]) -> str:
            """Read an offline candidate fixture."""
            return json.dumps(products, ensure_ascii=False)

        @tool("query_product_clause")
        def clause_reader(query: str, product_id: int) -> str:
            """Read an offline clause fixture."""
            return json.dumps({f"ref-{product_id}": source_snapshot(fixture_clause_chunk(
                product_id=product_id, clause_name=f"medical-{product_id}.pdf",
                section_path=["等待期"], content="等待期90天，实际承保需核保。",
            ))}, ensure_ascii=False)

        responses = [AIMessage("", tool_calls=[{
            "name": "query_candidate_products",
            "args": {"categories": ["medical"]}, "id": "candidates",
        }])]
        responses.extend(AIMessage("", tool_calls=[{
            "name": "query_product_clause",
            "args": {"query": "等待期与承保限制", "product_id": index},
            "id": f"clause-{index}",
        }]) for index in range(1, 9))
        responses.append(output_message(ResearchResult, {
            "status": "ready", "summary": "八款候选均已取得真实条款依据。",
            "findings": [{
                "product_id": index, "statement": "等待期90天，实际承保需核保。",
                "source_ids": [f"ref-{index}"],
                "quotes": [{"source_id": f"ref-{index}", "quote": "等待期90天，实际承保需核保。"}],
            } for index in range(1, 9)],
        }))
        model = RecordingModel(responses=responses)
        case = build_user_case({
            "messages": [HumanMessage("我30岁，比较八款医疗险的等待期与承保限制。")],
        }, ResearchRequest(
            requirements="比较八款医疗险的等待期与承保限制", categories=["medical"],
        ))

        with (
            specialist_settings(),
            patch.object(specialists, "build_chat_model", return_value=model),
            patch.object(specialists, "query_candidate_products", candidate_reader),
            patch.object(specialists, "query_product_clause", clause_reader),
        ):
            researcher = specialists.init_product_researcher()
            output = await researcher.ainvoke(
                {"messages": [HumanMessage(json.dumps({
                    "case": case.model_dump(mode="json"), "repair_report": None,
                }, ensure_ascii=False))]},
                internal_config(SimpleNamespace(config={})),
                context=InsuranceAgentContext(user_id=7),
            )

        bundle = collect_evidence(case, output["structured_response"], output["messages"])
        self.assertEqual(bundle.result.status, "ready")
        self.assertEqual([product["id"] for product in bundle.products], list(range(1, 9)))
        self.assertEqual(len(bundle.sources), 8)
        self.assertEqual(len(bundle.result.findings), 8)


if __name__ == "__main__":
    unittest.main()
