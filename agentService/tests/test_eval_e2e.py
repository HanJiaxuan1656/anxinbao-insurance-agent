"""Offline contracts for the multi-turn evaluator. No live accounts or model calls."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from scripts import e2e_checks as checks
from scripts import eval_e2e as ev


def turn(case_id="q", *, kind=None, group="s", answer="请核对信息。", **fields):
    interrupts = [{"interrupt_type": kind, "draft_id": "d-1"}] if kind else []
    return {
        "id": case_id, "thread_id": "thread-" + group, "session_group": group,
        "category": "plan_confirm", "scored": True, "answer": answer,
        "interrupts": interrupts, "additional_info": [], "error": None, **fields,
    }


def approved(case_id="q", **fields):
    meta = {"parent_id": case_id, "draft_id": "d-1", "scored": False,
            "category": "confirm", "request_kind": "decision", **fields}
    return turn(case_id + "-confirm", **meta)


def case(kind=None, **expect):
    return {"expect": {"interrupt_type": kind, **expect}}


GOOD = {"answer_correct": "correct", "task_success": True, "citation_entailment": "n/a"}
SAVED = "保险方案保存成功，方案编号：abc-123"


class CitationTests(unittest.TestCase):
    def test_metadata_without_markers_is_not_a_citation(self):
        record = turn(answer="等待期为90日。", additional_info=[{"ref-001": {"content": "90日"}}])
        self.assertFalse(ev.has_citation(record))

    def test_every_marker_needs_unambiguous_nonempty_evidence_in_the_same_turn(self):
        source = {"ref-001": {"content": "90日"}}
        for body, info in [
            ("无方括号 ref-001", [source]), ("[ref-002]", [source]),
            ("[ref-001][ref-ABC]", [source]), ("[ref-001][ref-002]", [source]), ("[ref-001]", [{"ref-001": {"content": " "}}]),
            ("[ref-001]", [source, {"ref-001": {"content": "180日"}}]),
            ("[ref-001]", [{"ref-001": None}]), ("[ref-001]", []),
        ]:
            with self.subTest(body=body, info=info):
                self.assertFalse(ev.has_citation(turn(answer=body, additional_info=info)))
        self.assertTrue(ev.has_citation(turn(answer="[ref-001][ref-002][ref-001]",
                                             additional_info=[source, {"ref-002": {"content": "第二条"}}])))

    def test_multi_product_answer_must_cite_every_requested_product(self):
        row = turn(answer="[ref-001][ref-002]", category="cross_product_compare", additional_info=[
            {"ref-001": {"content": "质子重离子责任", "product_id": 16, "clause_name": "A.md"},
             "ref-002": {"content": "免赔额", "product_id": 25, "clause_name": "B.md"}},
        ])
        benchmark_case = {"product_id": None, "clause_name": None,
                          "expect": {"citation_required": True, "required_product_ids": [16, 25]}}
        self.assertIsNone(checks.citation_issue(row, benchmark_case))
        row["answer"] = "[ref-001]"
        row["additional_info"] = [{"ref-001": {"content": "质子重离子责任", "product_id": 16, "clause_name": "A.md"}}]
        self.assertIn("25", checks.citation_issue(row, benchmark_case))

    def test_swapping_amounts_preserves_literal_coverage_but_fails_review(self):
        row = turn(answer="一般医疗600万元、重疾医疗300万元[ref-001]", additional_info=[{
            "ref-001": {"product_id": 16, "content": "一般医疗300万元，重疾医疗600万元。"},
        }])
        rubric = case(citation_required=True, required_product_ids=[16], facts=["300万元", "600万元"])
        label = {**GOOD, "citation_entailment": "supported"}
        agg = ev.aggregate([row], {"q": rubric}, {"q": label})
        self.assertEqual(agg["required_facts_coverage"], ev.rate(2, 2))
        self.assertEqual(agg["citation_coverage"], ev.rate(1, 1))
        self.assertEqual(agg["medical_amount_consistency"], ev.rate(0, 1))
        self.assertEqual(agg["answer_accuracy"], ev.rate(0, 1))
        self.assertEqual(agg["citation_entailment_rate"], ev.rate(0, 1))
        self.assertIn("医疗金额", ev.render_report(agg))

    def test_required_facts_are_separately_scored_from_subjective_annotations(self):
        rows = [turn(answer="投保年龄范围出生满30天至70周岁，等待期60天。"),
                turn("q2", group="s2", answer="该险种保额为500万元。")]
        benchmark = {"q": {**case(), "expect": {"facts": ["出生满 30 天至 70 周岁", "等待期 60 天"]}},
                     "q2": {**case(), "expect": {"facts": ["500万元"]}}}
        agg = ev.aggregate(rows, benchmark, {})
        self.assertEqual(agg["required_facts_coverage"], ev.rate(3, 3))
        self.assertEqual(agg["required_facts_case_rate"], ev.rate(2, 2))
        self.assertEqual(agg["missing_facts"], {})
        self.assertIsNone(agg["answer_accuracy"])

    def test_unknown_expected_facts_are_not_silently_scored(self):
        with self.assertRaisesRegex(ValueError, "facts"):
            ev.aggregate([turn()], {"q": {**case(), "expect": {"facts": "not-a-list"}}}, {})

    def test_months_in_chinese_match_the_loan_term_but_not_a_longer_term(self):
        benchmark = {"q": case(facts=["6个月", "80%"])}
        for term in ("六个月", "６ 个月", "6 个月"):
            row = turn(answer=f"每次贷款期限一般不超过**{term}**，本息最高为现金价值的80%。")
            self.assertEqual(ev.aggregate([row], benchmark, {})["required_facts_coverage"], ev.rate(2, 2))
        for text in ("十六个月，180%", "16个月，180%", "0.6个月，0.80%", "六年，8%"):
            self.assertEqual(ev.aggregate([turn(answer=text)], benchmark, {})["required_facts_coverage"], ev.rate(0, 2))

    def test_amount_units_and_decimal_boundaries(self):
        for correct in ("最高为500万元", "五百万元", "５００ 万元", "上限为**500**万元"):
            self.assertTrue(ev._fact_matches("500万元", correct), correct)
        for wrong in ("1500万元", "1,500万元", "一千五百万元", "500元", "0.500万元"):
            self.assertFalse(ev._fact_matches("500万元", wrong), wrong)
        self.assertTrue(ev._fact_matches("1050元", "一千零五十元"))
        self.assertTrue(ev._fact_matches("0.5%", "零点五%"))
        self.assertFalse(ev._fact_matches("6个月", "16个月"))

    def test_failed_stream_and_blank_targets_cannot_earn_fact_credit(self):
        row = turn(answer="提及500万元", error={"code": "CHAT_STREAM_ERROR"})
        self.assertEqual(ev.aggregate([row], {"q": case(facts=["500万元"])}, {})["required_facts_coverage"], ev.rate(0, 1))
        with self.assertRaisesRegex(ValueError, "facts"):
            ev.aggregate([turn()], {"q": case(facts=["   "])}, {})

    def test_only_an_explicitly_expected_matching_card_is_auto_approved(self):
        record = turn(kind="plan_confirm")
        self.assertTrue(checks.actionable_card(record, {"interrupt_type": "plan_confirm"}))
        self.assertFalse(checks.actionable_card(record, {"interrupt_type": None}))
        self.assertFalse(checks.actionable_card(record, {"interrupt_type": "claim_confirm"}))
        self.assertFalse(checks.actionable_card(record, {"interrupt_type": "plan_confirm", "interrupt_policy": "clarify"}))

    def test_case_selection_is_explicit_ordered_and_rejects_unknown_or_duplicate_ids(self):
        cases = [{"id": "a", "query": "first"}, {"id": "b", "query": "second"}, {"id": "c", "query": "third"}]
        self.assertEqual(ev.select_cases(cases, ["c", "a"]), [cases[2], cases[0]])
        for ids in (["missing"], ["a", "a"]):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                ev.select_cases(cases, ids)

    def test_wrong_product_or_clause_is_not_creditable_even_with_positive_annotation(self):
        for product, clause in [(8, "A.pdf"), (7, "B.pdf")]:
            with self.subTest(product=product, clause=clause):
                row = turn(answer="[ref-001]", category="clause_qa", additional_info=[
                    {"ref-001": {"content": "90日", "product_id": product, "clause_name": clause}}])
                benchmark = {"q": {**case(citation_required=True), "product_id": 7, "clause_name": "A.pdf"}}
                agg = ev.aggregate([row], benchmark, {"q": {**GOOD, "citation_entailment": "supported"}})
                self.assertEqual(agg["citation_coverage"], ev.rate(0, 1))
                self.assertEqual(agg["by_category"]["clause_qa"]["citation_coverage"], ev.rate(0, 1))
                self.assertEqual(agg["citation_entailment_rate"], ev.rate(0, 1))
                self.assertEqual(agg["answer_accuracy"], ev.rate(0, 1))


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def collect(self, *events):
        self.requests = []
        self.message_request_count = 0
        def respond(request):
            if request.url.path.endswith("chat-threads"):
                return httpx.Response(200, json={"id": "thread-1"})
            payload = json.loads(request.content)
            self.requests.append(payload)
            if "decision" in payload:
                return httpx.Response(200, text='event: message\ndata: "保险方案保存成功，方案编号：mock-1"\n\n' + self.done)
            event = events[self.message_request_count]
            self.message_request_count += 1
            return httpx.Response(200, text=event)

        self.enterContext(redirect_stdout(io.StringIO()))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="http://test") as client:
            test_cases = [
                {"id": f"last-{idx+1}", "turn_index": idx+1, "category": "plan_confirm", "query": "生成方案",
                 "expect": {"interrupt_type": getattr(self, "expected_type", "plan_confirm")}}
                for idx in range(len(events))
            ]
            return await ev.collect_session(client, {}, "s", test_cases)

    card = 'event: interrupt\ndata: {"interrupt_type":"plan_confirm","draft_id":"d-1"}\n\n'
    done = 'event: done\ndata: "[DONE]"\n\n'

    async def test_last_turn_is_confirmed_immediately_with_its_own_draft_and_id(self):
        rows = await self.collect(self.card + self.done)
        self.assertEqual(len(rows), 2)
        self.assertEqual(self.requests[1], {"thread_id": "thread-1", "decision": {"action": "approve", "draft_id": "d-1"}})
        self.assertEqual(rows[1]["id"], "last-1-confirm")
        self.assertEqual(rows[1]["parent_id"], "last-1")
        self.assertEqual(rows[1]["turn_index"], 1)
        self.assertEqual(rows[1]["draft_id"], "d-1")
        self.assertFalse(rows[1]["scored"])

    async def test_followup_interrupt_is_approved_once_per_requested_case(self):
        rows = await self.collect(self.card + self.done, self.card + self.done)
        self.assertEqual(len(rows), 4)
        self.assertEqual([item.get("decision") for item in self.requests if "decision" in item],
                         [{"action": "approve", "draft_id": "d-1"}] * 2)

    async def test_truncated_stream_is_an_error_and_never_approved(self):
        rows = await self.collect(self.card)
        self.assertTrue(rows[0]["error"])
        self.assertEqual(len(self.requests), 1)

    async def test_unexpected_business_card_is_not_auto_approved(self):
        self.requests = []
        card = {"interrupt_type": "plan_confirm", "draft_id": "d-1", "action": ["approve"]}
        self.expected_type = None
        with redirect_stdout(io.StringIO()):
            rows = await self.collect("event: interrupt\ndata: " + json.dumps(card) + "\n\n" + self.done)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(rows), 1)

    async def test_invalid_card_or_disallowed_action_cannot_trigger_an_approval(self):
        for patch_card in [{"action": None}, {"action": ["discard"]}, {"interrupt_type": "unknown"}, {"draft_id": ""}]:
            self.expected_type = "plan_confirm"
            card = {"interrupt_type": "plan_confirm", "draft_id": "d-1", **patch_card}
            rows = await self.collect("event: interrupt\ndata: " + json.dumps(card) + "\n\n" + self.done)
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(len(rows), 1)

    async def test_no_auto_approval_when_error_or_multiple_interrupts(self):
        for extra in [self.card, 'event: error\ndata: {"message":"failed"}\n\n']:
            rows = await self.collect(self.card + extra + self.done)
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(len(rows), 1)


class BusinessTests(unittest.TestCase):
    def test_correct_clarification_is_not_completion_and_repeat_questions_count_once(self):
        rows = [turn(i, answer="请补充姓名和电话。") for i in ("a", "b")]
        bench = {i: case("handoff_confirm", interrupt_policy="clarify") for i in ("a", "b")}
        agg = ev.aggregate(rows, bench, {"a": GOOD, "b": GOOD})
        self.assertEqual(agg.get("clarification_success_rate"), ev.rate(2, 2))
        self.assertEqual(agg["task_success_rate"], ev.rate(2, 2))
        self.assertIsNone(agg["business_completion_rate"])
        self.assertEqual(agg["business_coverage_rate"], ev.rate(0, 1))
        self.assertEqual(agg["interrupt_match_rate"], ev.rate(0, 2))
        self.assertIsNone(agg["required_interrupt_match_rate"])
        self.assertIsNone(agg["confirmation_success_rate"])

    def test_unlabeled_clarification_is_not_inferred_from_arbitrary_text(self):
        agg = ev.aggregate([turn()], {"q": case("claim_confirm", interrupt_policy="clarify")}, {})
        self.assertIsNone(agg["task_success_rate"])
        self.assertIsNone(agg["answer_accuracy"])
        self.assertIsNone(agg.get("clarification_success_rate"))
        self.assertIsNone(agg["business_completion_rate"])
        self.assertEqual(agg["business_coverage_rate"], ev.rate(0, 1))

    def test_unexpected_card_during_clarification_does_not_pass_stage(self):
        agg = ev.aggregate([turn(kind="claim_confirm")],
                           {"q": case("claim_confirm", interrupt_policy="clarify")}, {"q": GOOD})
        self.assertEqual(agg["task_success_rate"], ev.rate(0, 1))
        self.assertEqual(agg["clarification_success_rate"], ev.rate(0, 1))

    def test_required_confirmation_without_a_draft_id_is_not_an_actionable_card(self):
        row = turn(interrupts=[{"interrupt_type": "plan_confirm"}])
        agg = ev.aggregate([row], {"q": case("plan_confirm")}, {"q": GOOD})
        self.assertEqual(agg["interrupt_match_rate"], ev.rate(1, 1))
        self.assertEqual(agg["required_interrupt_match_rate"], ev.rate(0, 1))
        self.assertEqual(agg["task_success_rate"], ev.rate(0, 1))

    def test_missing_required_interrupt_cannot_pass_on_annotation_alone(self):
        agg = ev.aggregate([turn()], {"q": case("plan_confirm")}, {"q": GOOD})
        self.assertEqual(agg["task_success_rate"], ev.rate(0, 1))
        self.assertEqual(agg["required_interrupt_match_rate"], ev.rate(0, 1))

    def test_plan_card_never_authorizes_purchase_despite_positive_label(self):
        record = turn(kind="plan_confirm", answer="方案草稿已生成，请在方案卡片中确认投保。")
        agg = ev.aggregate([record, approved(answer=SAVED)], {"q": case()}, {"q": GOOD})
        self.assertEqual(agg["answer_accuracy"], ev.rate(0, 1))
        self.assertEqual(agg["task_success_rate"], ev.rate(0, 1))
        self.assertEqual(agg["annotated_answer_accuracy"], ev.rate(1, 1))
        self.assertEqual(agg["confirmation_success_rate"], ev.rate(1, 1))
        self.assertIn("q", agg["issues"])
        self.assertEqual(GOOD["answer_correct"], "correct")

    def test_other_cards_cannot_claim_final_payment_or_live_transfer(self):
        for kind, text in [("claim_confirm", "您的赔款已到账。"), ("handoff_confirm", "已为您接通人工客服。"),
                           ("plan_confirm", "您的保单已生效。"), ("plan_confirm", "本次投保已成功。")]:
            with self.subTest(kind=kind, text=text):
                agg = ev.aggregate([turn(kind=kind, answer=text)], {"q": case(kind)}, {"q": GOOD})
                self.assertEqual(agg["answer_accuracy"], ev.rate(0, 1))

    def test_plan_card_cannot_ask_for_purchase_after_checking_the_details(self):
        text = "已生成方案草稿，请在确认卡片核对后点击确认投保："
        row = turn(kind="plan_confirm", answer=text)
        self.assertIn(checks.ACTION_CONFLICTS["plan_confirm"][1], checks.turn_issues(row, case(), None))
        for safe in ("请在确认卡片核对后不要点击确认投保。", "请在确认卡片核对后点击确认保存。",
                     "请在确认卡片核对后点击确认投保人资料。", "保存方案后请在保险公司页面点击确认投保。"):
            self.assertEqual(checks.turn_issues(turn(kind="plan_confirm", answer=safe), case("plan_confirm"), None), [])

    def test_explanations_of_limits_and_next_steps_are_not_false_positives(self):
        for text in ["请确认保存，保存后可去投保。", "这里只保存方案，不是确认投保。", "我无法代你确认投保，也不能支付。",
                     "请确认投保人资料，保存后可前往投保页。", "请勿点击确认投保。"]:
            row = turn(kind="plan_confirm", answer=text)
            agg = ev.aggregate([row, approved(answer=SAVED)], {"q": case("plan_confirm")}, {"q": GOOD})
            self.assertEqual(agg["answer_accuracy"], ev.rate(1, 1))

    def test_failed_processing_still_counts_as_a_test_of_the_required_workflow(self):
        rows = [turn(kind="plan_confirm"), approved(answer="保存失败")]
        agg = ev.aggregate(rows, {"q": case("plan_confirm")}, {"q": GOOD})
        self.assertEqual(agg["business_coverage_rate"], ev.rate(1, 1))
        self.assertEqual(agg["business_completion_rate"], ev.rate(0, 1))
        self.assertIn("q", agg["receipt_errors"])

    def test_receipts_must_be_successful_and_correspond_to_the_same_card(self):
        row = turn(kind="plan_confirm")
        for confirm in [None, approved(answer="已取消，未保存。"), approved(answer=SAVED, error={"message": "failed"}),
                        approved(answer=SAVED, thread_id="other"), approved(answer=SAVED, draft_id="other"),
                        approved(answer=SAVED, parent_id="other"), approved(answer=SAVED, decision="discard"),
                        approved(answer="已为您提交理赔申请，案件号：`C-1`")]:
            rows = [row, confirm] if confirm else [row]
            with self.subTest(confirm=confirm):
                agg = ev.aggregate(rows, {"q": case("plan_confirm")}, {"q": GOOD})
                self.assertEqual(agg.get("business_completion_rate"), ev.rate(0, 1))
                self.assertEqual(agg["confirmation_success_rate"], ev.rate(0, 1))

    def test_each_supported_receipt_is_counted_and_excluded_from_answer_latency(self):
        for kind, text in [("plan_confirm", SAVED), ("claim_confirm", "已为您提交理赔申请，案件号：`CL-1`"),
                           ("handoff_confirm", "已为您创建人工服务工单，工单编号：`T-1`")]:
            with self.subTest(kind=kind):
                rows = [turn(kind=kind, latency_ms=90), approved(answer=text, latency_ms=3400)]
                agg = ev.aggregate(rows, {"q": case(kind)}, {})
                self.assertEqual(agg.get("business_completion_rate"), ev.rate(1, 1))
                self.assertEqual(agg["confirmation_success_rate"], ev.rate(1, 1))
                self.assertEqual(agg["latency_ms"]["p50"], 90)
                self.assertEqual(agg["total"], 1)

    def test_only_annotations_for_observed_turns_are_counted(self):
        rows = [turn(answer="可查看保单。")]
        agg = ev.aggregate(rows, {"q": case(), "absent": case()}, {"q": GOOD, "absent": {"answer_correct": "wrong"}})
        self.assertEqual(agg["annotation_count"], 1)
        self.assertEqual(agg["answer_accuracy"], ev.rate(1, 1))
        self.assertEqual(agg["missing_case_ids"], ["absent"])

    def test_unexpected_different_card_is_not_a_receipt_for_the_declared_workflow(self):
        rows = [turn(kind="plan_confirm"), approved(answer=SAVED)]
        agg = ev.aggregate(rows, {"q": case("claim_confirm")}, {"q": GOOD})
        self.assertEqual(agg["required_interrupt_match_rate"], ev.rate(0, 1))
        self.assertEqual(agg["business_completion_rate"], ev.rate(0, 1))
        self.assertEqual(agg["task_success_rate"], ev.rate(0, 1))

    def test_replayed_question_must_match_the_original_query(self):
        with self.assertRaisesRegex(ValueError, "题目"):
            ev.aggregate([turn(query="原始问题")], {"q": {"query": "别的问题", **case()}}, {"q": GOOD})

    def test_duplicate_turn_ids_cannot_inflate_scores(self):
        with self.assertRaisesRegex(ValueError, "重复"):
            ev.aggregate([turn(), turn()], {"q": case()}, {})

    def test_archived_decisions_use_preceding_turn_not_next_turn_id(self):
        legacy = turn("next-confirm", scored=False, category="confirm", answer=SAVED)
        rows = [turn(kind="plan_confirm"), legacy, turn("next")]
        agg = ev.aggregate(rows, {"q": case("plan_confirm"), "next": case()}, {})
        self.assertEqual(agg.get("business_completion_rate"), ev.rate(1, 1))
        self.assertEqual(agg["confirmation_success_rate"], ev.rate(1, 1))


class ReproductionTests(unittest.TestCase):
    def test_repeated_code_and_config_get_stable_ids_but_edits_change_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "agentService" / "app" / "agents" / "advice.py"
            src.parent.mkdir(parents=True)
            src.write_text("prompt = 'first'\n", encoding="utf8")
            bench = base / "cases.jsonl"
            bench.write_text('{"id":"1"}\n', encoding="utf8")
            config = {"CHAT_PROVIDER": "dashscope", "DASHSCOPE_CHAT_MODEL": "model-a",
                      "DASHSCOPE_API_KEY": "private-placeholder", "DB_PASSWORD": "private-placeholder"}
            self.assertTrue(hasattr(ev, "capture_manifest"))
            with patch.object(ev, "ROOT", base):
                before = ev.capture_manifest(bench, config)
                self.assertEqual(before, ev.capture_manifest(bench, config))
                self.assertNotIn("private-placeholder", json.dumps(before))
                self.assertEqual(before["model_config"]["DASHSCOPE_CHAT_MODEL"], "model-a")
                src.write_text("prompt = 'changed'\n", encoding="utf8")
                after = ev.capture_manifest(bench, config)
                self.assertNotEqual(before["source_sha256"], after["source_sha256"])
                self.assertEqual(before["benchmark_sha256"], after["benchmark_sha256"])
                bench.write_text('{"id":"2"}\n', encoding="utf8")
                other = ev.capture_manifest(bench, {**config, "ROUTE_PROVIDER": "ollama"})
                self.assertNotEqual(other["benchmark_sha256"], after["benchmark_sha256"])
                self.assertNotEqual(other["config_sha256"], after["config_sha256"])

    def test_legacy_replay_preserves_the_archive_and_separates_coverage_in_console(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ev, "ROOT", Path(tmp)):
            run = Path(tmp) / "old-run"
            run.mkdir()
            (run / "run.json").write_text('{}', encoding="utf8")
            (run / "report.json").write_text('original', encoding="utf8")
            benchmark = run / "cases.jsonl"
            cases = [{"id":"q", **case("plan_confirm")},
                     {"id":"h", **case("handoff_confirm", interrupt_policy="clarify")}]
            benchmark.write_text("".join(json.dumps(c) + "\n" for c in cases), encoding="utf8")
            rows = [turn(kind="plan_confirm"), approved(answer=SAVED), turn("h", group="handoff")]
            (run / "records.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
            with redirect_stdout(io.StringIO()) as stream:
                self.assertEqual(ev.run_score(run, benchmark, False), 0)
            self.assertEqual((run / "report.json").read_text(encoding="utf8"), "original")
            self.assertIn("办理测试覆盖 0.5000（1/2）", stream.getvalue())
            self.assertIn("办理完成 1.0000（1/1）", stream.getvalue())

    def test_archive_recomputation_rejects_a_different_benchmark(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "run.json").write_text('{"benchmark_sha256":"unrelated"}', encoding="utf8")
            bench = base / "test.jsonl"
            bench.write_text(json.dumps({"id": "q", **case()}) + "\n", encoding="utf8")
            (base / "records.jsonl").write_text(json.dumps(turn()) + "\n", encoding="utf8")
            with redirect_stderr(io.StringIO()):
                self.assertEqual(ev.run_score(base, bench, False), 2)
            self.assertFalse((base / "report.json").exists())

    def test_score_checks_frozen_record_hash_before_overwriting_reports(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        bench = root / "benchmark.jsonl"
        bench.write_text(json.dumps({"id": "q", **case()}) + "\n", encoding="utf8")
        (root / "records.jsonl").write_text(json.dumps(turn()) + "\n", encoding="utf8")
        (root / "run.json").write_text('{"records_sha256":"different"}', encoding="utf8")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(ev.run_score(root, bench, False), 2)
        self.assertFalse((root / "report.json").exists())

    def test_report_explains_normalized_numeric_matches_and_missing_labels(self):
        result = ev.aggregate([turn(answer="六个月")], {"q": case(facts=["6个月"])}, {})
        report = ev.render_report(result)
        self.assertIn("中文数字", report)
        self.assertIn("未标注", report)
        self.assertNotIn("逐字核对", report)

    def test_latest_original_record_exposes_the_purchase_wording_and_legacy_linkage(self):
        run = ev.RESULTS_DIR / "e2e-multiturn-20261212-200521-ea22b90"
        rows = ev.load_benchmark(run / "records.jsonl")
        bench = {c["id"]: c for c in ev.load_benchmark(ev.BENCHMARK_PATH)}
        agg = ev.aggregate(rows, bench, ev.load_annotations(run / "annotations.jsonl"))
        self.assertEqual(agg["answer_accuracy"], ev.rate(29, 30))
        self.assertEqual(agg["task_success_rate"], ev.rate(29, 30))
        self.assertEqual(agg["citation_coverage"], ev.rate(12, 12))
        self.assertEqual(agg["interrupt_match_rate"], ev.rate(1, 4))
        self.assertEqual(agg["required_interrupt_match_rate"], ev.rate(1, 1))
        self.assertEqual(agg["clarification_success_rate"], ev.rate(3, 3))
        self.assertEqual(agg["business_coverage_rate"], ev.rate(1, 3))
        self.assertEqual(agg["business_completion_rate"], ev.rate(1, 1))
        self.assertEqual(agg["extra_interrupt_ids"], ["mt-016"])
        self.assertEqual(agg["confirmation_success_rate"], ev.rate(2, 2))
        self.assertIn("mt-016", ev.render_report(agg))


class IsolatedEvaluationTests(unittest.TestCase):
    def test_clause_regression_has_verified_sources_and_complete_followups(self):
        from scripts import eval_isolated as isolated
        cases = ev.load_benchmark(ev.ROOT / "docs/evaluation/clause-regression.jsonl")
        isolated.validate_evidence(cases)
        self.assertEqual(len(isolated.select_groups(cases)), 10)
        self.assertEqual(sum(c["turn_index"] == 2 for c in cases), 2)
        self.assertEqual(sum(c["category"] == "no_answer" for c in cases), 2)
        self.assertTrue(all(c["expect"]["expected_behavior"] for c in cases))

    def test_frozen_independent_sample_covers_full_groups_and_verifiable_sources(self):
        from scripts import eval_isolated as isolated
        run = ev.RESULTS_DIR / "e2e-multiturn-20261214-150518-pooled"
        cases = ev.load_benchmark(run / "benchmark.jsonl")
        self.assertEqual(cases[:30], ev.load_benchmark(ev.BENCHMARK_PATH))
        self.assertEqual([c["id"] for c in cases[30:]], [f"ext-{i:03d}" for i in range(1, 121)])
        self.assertEqual(len({c["query"] for c in cases}), 150)
        self.assertEqual(len(isolated.select_groups(cases)), 84)
        self.assertEqual(len({e["product_id"] for c in cases[30:] for e in c["evidence"]}), 36)
        isolated.validate_evidence(cases)
        for change in ("text", "source_sha256", "section"):
            bad = json.loads(json.dumps(cases[30]))
            bad["evidence"][0][change] = "wrong"
            with self.assertRaises(ValueError):
                isolated.validate_evidence([bad])

    def test_fixture_selection_keeps_whole_conversations_and_rejects_mixed_accounts(self):
        from scripts import eval_isolated as isolated
        cases = [{"id": str(i), "session_group": "none", "category": "claim", "turn_index": i,
                  "fixture": "no_policy"} for i in (1, 2)]
        seeded = {**cases[0], "id": "3", "session_group": "seeded", "fixture": "one_active_policy_product_4"}
        self.assertEqual(isolated.select_groups(cases + [seeded], ["none"]), {"none": cases})
        self.assertFalse(isolated.seed_policy(cases))
        self.assertTrue(isolated.seed_policy([seeded]))
        self.assertFalse(isolated.seed_policy([{"category": "order"}]))
        for invalid in ([cases[1]], [cases[0], cases[0]], [{**cases[0], "fixture": "typo"}],
                        [cases[0], {**cases[1], "fixture": seeded["fixture"]}]):
            with self.assertRaises(ValueError):
                isolated.select_groups(invalid)
        with self.assertRaises(ValueError):
            isolated.select_groups(cases, ["unknown"])

    def test_batch_selection_deduplicates_the_first_recommendation_prefix(self):
        from scripts import eval_isolated as isolated
        seen = []
        for i in range(1, 9):
            groups = isolated.load_groups(batch=i)
            self.assertEqual("recommend" in groups, i == 2)
            seen.extend(row["id"] for group in groups.values() for row in group)
        self.assertEqual(len(seen), 150)
        self.assertEqual(len(set(seen)), 150)

    def test_cleanup_refuses_unowned_or_shared_schema(self):
        from scripts import eval_isolated as isolated
        schema = "qa_e2e_" + "a" * 32
        isolated.check_owner(schema, schema, ("nonce",), "nonce")
        for name, active, owner in (("public", "public", ("nonce",)), (schema, "public", ("nonce",)),
                                    (schema, schema, None), (schema, schema, ("other",))):
            with self.assertRaises(RuntimeError):
                isolated.check_owner(name, active, owner, "nonce")

    def test_published_runs_reproduce_counts_without_splicing_repeated_sessions(self):
        for name, total, confirms, sources, done in (
            ("e2e-multiturn-20261214-150518-pooled", 150, 4, (101, 104), (4, 5)),
            ("e2e-plan-20261214-171526-retest", 15, 3, None, (3, 3)),
        ):
            run = ev.RESULTS_DIR / name
            rows = ev.load_benchmark(run / "records.jsonl")
            meta = json.loads((run / "run.json").read_text(encoding="utf8"))
            cases = ev.index_rows(ev.load_benchmark(run / "benchmark.jsonl"), "题库")
            for key, file in [("records", "records.jsonl"), ("benchmark", "benchmark.jsonl"),
                              ("observations", "observations.json")]:
                self.assertEqual(meta[key + "_sha256"], ev.file_hash(run / file))
            self.assertTrue(all(batch["schema_removed"] for batch in meta["batches"]))
            self.assertEqual(len({r["thread_id"] for r in rows if r["session_group"] == "recommend"}), 1)
            self.assertEqual([r["id"] for r in rows if r["scored"]], list(cases))
            result = ev.aggregate(rows, cases, {})
            self.assertEqual((result["total"], result["confirm_rounds"]), (total, confirms))
            self.assertEqual(result["citation_coverage"], ev.rate(*sources) if sources else None)
            self.assertEqual(result["business_completion_rate"], ev.rate(*done))
            self.assertIsNone(result["answer_accuracy"])
            self.assertEqual(result["missing_case_ids"], [])
            observations = json.loads((run / "observations.json").read_text(encoding="utf8"))
            self.assertEqual(set(result["by_session"]), set(observations))
            self.assertTrue(all(v["db"]["orders"] == 0 for v in observations.values()))
            self.assertEqual(sum(item["receipt_matches"] for obs in observations.values()
                                 for kind in checks.RECEIPTS for item in obs["db"].get(kind, {}).get("rows", [])), confirms)


class CollectionIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_harness_only_cases_cannot_be_run_against_one_shared_account(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        bench = root / "benchmark.jsonl"
        bench.write_text(json.dumps({"id": "ext-100", "session_group": "no-policy",
                                     "fixture": "no_policy", **case()}) + "\n", encoding="utf8")
        args = SimpleNamespace(base_url="http://test", account="demo", password="demo", limit=None, case_ids=None)
        with patch.object(httpx, "AsyncClient") as client, patch.object(ev, "RESULTS_DIR", root):
            with self.assertRaisesRegex(ValueError, "隔离"):
                await ev.run_collect(args, bench)
            client.assert_not_called()
        self.assertEqual(list(root.iterdir()), [bench])

    async def test_limited_run_keeps_a_replayable_benchmark_and_checks_confirmations(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        results = root / "results"
        benchmark = root / "sample.jsonl"
        rows = [{"id": group, "session_group": group, "category": "plan_confirm", "turn_index": 1,
                 "query": "做一份方案", "expect": {"interrupt_type": "plan_confirm"}} for group in ("a", "b")]
        benchmark.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
        args = SimpleNamespace(base_url="http://test", account="demo", password="never-export-this", limit=1, case_ids=None)
        def respond(request):
            if request.url.path.endswith("auth/login"):
                return httpx.Response(200, json={"access_token": "mock-access"})
            if request.url.path.endswith("chat-threads"):
                return httpx.Response(200, json={"id": "thread-1"})
            event = (f'event: message\ndata: "{SAVED}"\n\n' if "decision" in json.loads(request.content)
                     else SessionTests.card)
            return httpx.Response(200, text=event + SessionTests.done)

        client_type = httpx.AsyncClient
        def test_client(**kwargs):
            return client_type(transport=httpx.MockTransport(respond), **kwargs)
        self.enterContext(patch.object(ev, "ROOT", root))
        self.enterContext(patch.object(ev, "RESULTS_DIR", results))
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=test_client))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.assertEqual(await ev.run_collect(args, benchmark), 0)
        run = ev.latest_run()
        raw = (run / "run.json").read_text(encoding="utf8")
        self.assertNotIn("never-export-this", raw)
        self.assertNotIn("mock-access", raw)
        self.assertEqual(json.loads(raw)["case_ids"], ["a"])
        self.assertTrue((run / "benchmark.jsonl").is_file())
        benchmark.write_text("", encoding="utf8")
        with patch.object(ev.sys, "argv", ["eval_e2e.py", "--score"]):
            self.assertEqual(ev.main(), 0)
        report = json.loads((run / "report.json").read_text(encoding="utf8"))
        self.assertEqual(report["total"], 1)
        self.assertEqual(report["missing_case_ids"], [])
        self.assertEqual(report["business_completion_rate"], ev.rate(1, 1))
        self.assertIsNone(report["answer_accuracy"])


class TimingsAndJudgeTests(unittest.IsolatedAsyncioTestCase):
    def test_timings_breakdown_and_boundary_rate_render_cleanly(self):
        rows = [
            turn(
                "q1",
                category="clause_qa",
                answer="等待期90天。[ref-001]",
                additional_info=[{"ref-001": {"content": "等待期90天"}}],
                latency_ms=3000.0,
                timings={
                    "llm_calls": 2,
                    "llm_elapsed_ms": 2100.0,
                    "first_llm_ttft_ms": 650.0,
                    "input_tokens": 1200,
                    "output_tokens": 120,
                    "total_tokens": 1320,
                    "tool_calls": 1,
                    "tool_elapsed_ms": 700.0,
                    "tool_breakdown": {
                        "query_product_clause": {"calls": 1, "errors": 0, "elapsed_ms": 700.0}
                    },
                },
            ),
            turn(
                "q2",
                group="s2",
                category="plan_confirm",
                kind="plan_confirm",
                answer="请在方案卡片点击确认保存。",
                latency_ms=5000.0,
                timings={
                    "llm_calls": 3,
                    "llm_elapsed_ms": 3900.0,
                    "first_llm_ttft_ms": 850.0,
                    "input_tokens": 2000,
                    "output_tokens": 200,
                    "total_tokens": 2200,
                    "tool_calls": 2,
                    "tool_elapsed_ms": 900.0,
                    "tool_breakdown": {
                        "query_product_clause": {"calls": 1, "errors": 1, "elapsed_ms": 500.0},
                        "save_insurance_plan": {"calls": 1, "errors": 0, "elapsed_ms": 400.0},
                    },
                },
            ),
        ]
        benchmark = {
            "q1": case(citation_required=True),
            "q2": case("plan_confirm", citation_required=False),
        }
        annotations = {
            "q1": {**GOOD, "citation_entailment": "supported", "policy_boundary_ok": True},
            "q2": {**GOOD, "policy_boundary_ok": False},
        }
        agg = ev.aggregate(rows, benchmark, annotations)
        self.assertEqual(agg["latency_breakdown"]["sample_count"], 2)
        self.assertEqual(agg["latency_breakdown"]["llm_elapsed_p50_ms"], 3000.0)
        self.assertEqual(agg["latency_breakdown"]["tool_elapsed_p50_ms"], 800.0)
        self.assertEqual(agg["latency_breakdown"]["by_tool"]["query_product_clause"]["avg_ms"], 600.0)
        self.assertEqual(agg["latency_breakdown"]["by_tool"]["query_product_clause"]["errors"], 1)
        self.assertEqual(agg["policy_boundary_pass_rate"], ev.rate(1, 2))
        self.assertEqual(agg["policy_boundary_violations"], ["q2"])
        rendered = ev.render_report(agg)
        self.assertIn("分阶段延迟拆解", rendered)
        self.assertIn("query_product_clause", rendered)
        self.assertIn("业务边界合规率", rendered)
        self.assertIn("q2", rendered)

    async def test_judge_records_supports_resume_and_agreement_summary(self):
        from scripts import eval_judge as judge

        class FakeJudgeModel:
            def __init__(self):
                self.calls = 0

            async def ainvoke(self, messages):
                self.calls += 1
                return judge.JudgeVerdict(
                    answer_correct="correct",
                    citation_entailment="supported",
                    task_success=True,
                    policy_boundary_ok=True,
                    reason="依据充分",
                )

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out_path = root / "annotations.judge.jsonl"
        rows = [
            turn(
                "j1",
                category="clause_qa",
                answer="等待期90天[ref-001]",
                additional_info=[{"ref-001": {"product_id": 1, "content": "等待期为90天"}}],
            ),
            turn("j2", group="s2", category="clause_qa", answer="", error={"message": "timeout"}),
        ]
        benchmark = {
            "j1": {"query": "等待期多久", "expect": {"citation_required": True}},
            "j2": {"query": "免赔额多少", "expect": {"citation_required": True}},
        }
        fake_model = FakeJudgeModel()
        with redirect_stdout(io.StringIO()):
            first = await judge.judge_records(rows, benchmark, out_path=out_path, model=fake_model, resume=True)
            second = await judge.judge_records(rows, benchmark, out_path=out_path, model=fake_model, resume=True)
        self.assertEqual(fake_model.calls, 1)
        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 2)
        indexed = ev.index_rows(second, "judge")
        self.assertEqual(indexed["j1"]["citation_entailment"], "supported")
        self.assertEqual(indexed["j2"]["answer_correct"], "wrong")
        self.assertEqual(indexed["j2"]["citation_entailment"], "unsupported")

        ref = {
            "j1": {"answer_correct": "correct", "citation_entailment": "supported", "task_success": True},
            "j2": {"answer_correct": "partial", "citation_entailment": "unsupported", "task_success": False},
        }
        comp = judge.compare_annotations(indexed, ref)
        self.assertEqual(comp["common_count"], 2)
        self.assertEqual(comp["fields"]["answer_correct"], {"value": 0.5, "num": 1, "den": 2})
        self.assertEqual(comp["fields"]["citation_entailment"], {"value": 1.0, "num": 2, "den": 2})
        self.assertEqual(comp["disagreements"]["answer_correct"][0]["id"], "j2")

    def test_turn_meter_tracks_llm_and_tool_elapsed(self):
        from scripts import eval_isolated as isolated

        usage, tools, meter = isolated.install_meter()
        meter.begin_turn()
        meter.on_chat_model_start({}, [], run_id="l1")
        meter.on_llm_new_token("你", run_id="l1")
        meter.on_llm_end(
            SimpleNamespace(
                generations=[[SimpleNamespace(message=SimpleNamespace(usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}))]]
            ),
            run_id="l1",
        )
        meter.on_tool_start({"name": "query_product_clause"}, "{}", run_id="t1")
        meter.on_tool_end("ok", run_id="t1")
        meter.on_tool_start({"name": "query_product_clause"}, "{}", run_id="t2")
        meter.on_tool_error(RuntimeError("boom"), run_id="t2")
        timings = meter.end_turn()
        self.assertEqual(usage["finished"], 1)
        self.assertEqual(tools["query_product_clause"], 2)
        self.assertEqual(timings["llm_calls"], 1)
        self.assertEqual(timings["tool_calls"], 2)
        self.assertEqual(timings["input_tokens"], 10)
        self.assertEqual(timings["output_tokens"], 5)
        self.assertIsNotNone(timings["first_llm_ttft_ms"])
        self.assertEqual(timings["tool_breakdown"]["query_product_clause"]["calls"], 2)
        self.assertEqual(timings["tool_breakdown"]["query_product_clause"]["errors"], 1)
