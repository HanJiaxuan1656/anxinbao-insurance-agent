"""Offline invariants for user-sourced, subject-scoped case facts."""

from copy import deepcopy
from decimal import Decimal
import unittest

from pydantic import ValidationError

from app.agents.facts import (
    FactConflictError,
    FactLedger,
    FactUpdate,
    active_fact_conflicts,
    apply_fact_updates,
    confirmed_budget,
    pending_budget_turns,
)


def update(value, quote, *, field="annual_budget", subject="self",
           label="我", supersedes=None, confirmed=True):
    return FactUpdate(
        subject_id=subject, subject_label=label, field=field, value=value,
        source_quote=quote, supersedes=supersedes, confirmed=confirmed,
    )


class CaseFactTests(unittest.TestCase):
    def test_mother_and_self_budgets_never_share_a_scope(self):
        messages = ["我预算5000元，妈妈预算8000元。"]
        ledger = apply_fact_updates(None, [
            update("5000", "我预算5000元"),
            update("8000", "妈妈预算8000元", subject="mother", label="妈妈"),
        ], messages)
        self.assertEqual(confirmed_budget(ledger, "self"), Decimal("5000"))
        self.assertEqual(confirmed_budget(ledger, "mother"), Decimal("8000"))
        self.assertEqual(active_fact_conflicts(ledger), [])
        self.assertEqual([r.source_turn for r in ledger.records], [0, 0])

    def test_mothers_label_cannot_reassign_a_self_quote(self):
        source = "我预算3000元"
        for label in ("妈妈", "我"):
            with self.subTest(label=label), self.assertRaises(ValueError):
                apply_fact_updates(None, [
                    update("3000", source, subject="mom", label=label),
                ], [source])

    def test_same_person_cannot_gain_a_new_id_to_reactivate_old_budget(self):
        messages = ["妈妈预算10000元", "妈妈更正预算5000元"]
        ledger = apply_fact_updates(None, [
            update("10000", messages[0], subject="mother", label="妈妈"),
        ], messages)
        ledger = apply_fact_updates(ledger, [
            update("5000", messages[1], subject="mother", label="妈妈", supersedes=ledger.records[0].fact_id),
        ], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [
                update("10000", messages[0], subject="person2", label="妈妈"),
            ], messages)
        self.assertEqual(confirmed_budget(ledger, "mother"), Decimal("5000"))
        self.assertIsNone(confirmed_budget(ledger, "person2"))

    def test_role_aliases_and_exact_names_keep_one_global_subject_id(self):
        for first_label, first_quote, second_label, second_quote in (
            ("妈妈", "妈妈预算5000元", "母亲", "母亲预算8000元"),
            ("张女士", "张女士预算5000元", "张女士", "张女士预算8000元"),
        ):
            with self.subTest(label=first_label):
                messages = [first_quote, second_quote]
                ledger = apply_fact_updates(None, [
                    update("5000", first_quote, subject="person1", label=first_label),
                ], messages)
                with self.assertRaises(ValueError):
                    apply_fact_updates(ledger, [
                        update("8000", second_quote, subject="person2", label=second_label),
                    ], messages)

    def test_multi_person_quote_requires_a_narrower_subject_quote(self):
        source = "我预算3000元，妈妈预算5000元"
        with self.assertRaises(ValueError):
            apply_fact_updates(None, [
                update("3000", source, subject="mother", label="妈妈"),
            ], [source])

    def test_unlabelled_followup_is_ambiguous_after_multiple_subjects(self):
        messages = ["我预算3000元，妈妈预算5000元", "预算改为2000元"]
        ledger = apply_fact_updates(None, [
            update("3000", "我预算3000元"),
            update("5000", "妈妈预算5000元", subject="mother", label="妈妈"),
        ], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [
                update("2000", messages[1], supersedes=ledger.records[0].fact_id),
            ], messages)

    def test_unlabelled_followup_can_use_the_only_established_subject(self):
        messages = ["妈妈预算5000元", "预算改为2000元"]
        ledger = apply_fact_updates(None, [
            update("5000", messages[0], subject="mother", label="妈妈"),
        ], messages)
        ledger = apply_fact_updates(ledger, [
            update("2000", messages[1], subject="mother", label="妈妈", supersedes=ledger.records[0].fact_id),
        ], messages)
        self.assertEqual(confirmed_budget(ledger, "mother"), Decimal("2000"))

    def test_bare_numeric_followup_can_use_the_only_established_subject(self):
        messages = ["妈妈预算5000元", "2000"]
        ledger = apply_fact_updates(None, [
            update("5000", messages[0], subject="mother", label="妈妈"),
        ], messages)
        ledger = apply_fact_updates(ledger, [
            update("2000", "2000", subject="mother", label="妈妈", supersedes=ledger.records[0].fact_id),
        ], messages)
        self.assertEqual(confirmed_budget(ledger, "mother"), Decimal("2000"))

    def test_short_quote_cannot_hide_the_real_statements_subject(self):
        messages = ["我预算3000元", "妈妈预算5000元"]
        ledger = apply_fact_updates(None, [update("3000", messages[0])], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [update("5000", "5000")], messages)

    def test_short_quote_cannot_hide_monthly_or_age_context(self):
        for source, value, quote in (("我每月预算500元", "500", "500"),
                                     ("我30岁，预算3000元", "30", "30"),
                                     ("我预算15000元", "5000", "5000")):
            with self.subTest(source=source), self.assertRaises(ValueError):
                messages = ["我预算8000元", source]
                ledger = apply_fact_updates(None, [update("8000", messages[0])], messages)
                apply_fact_updates(ledger, [update(value, quote)], messages)

    def test_distinct_values_conflict_and_cannot_supply_a_budget(self):
        messages = ["我的预算5000元", "我预算改为8000元"]
        first = apply_fact_updates(None, [update("5000", messages[0])], messages)
        ledger = apply_fact_updates(first, [update("8000", messages[1])], messages)
        self.assertEqual([r.status for r in ledger.records], ["conflict", "conflict"])
        self.assertEqual(len(active_fact_conflicts(ledger, "self")), 2)
        self.assertEqual(active_fact_conflicts(ledger, "mother"), [])
        with self.assertRaises(FactConflictError):
            confirmed_budget(ledger, "self")

    def test_explicit_later_correction_preserves_superseded_history(self):
        messages = ["我的预算5000元", "更正，我的预算8000元"]
        original = apply_fact_updates(None, [update("5000", messages[0])], messages)
        prior_id = original.records[0].fact_id
        ledger = apply_fact_updates(original, [
            update("8000", messages[1], supersedes=prior_id),
        ], messages)
        self.assertEqual([r.status for r in ledger.records], ["superseded", "confirmed"])
        self.assertEqual(ledger.records[1].supersedes, prior_id)
        self.assertEqual(ledger.records[1].source_turn, 1)
        self.assertEqual(confirmed_budget(ledger, "self"), Decimal("8000"))
        self.assertEqual(original.records[0].status, "confirmed")

    def test_replaying_correction_is_idempotent_even_after_old_target_was_superseded(self):
        messages = ["我的预算5000元", "更正，我的预算8000元"]
        ledger = apply_fact_updates(None, [update("5000", messages[0])], messages)
        correction = update("8000", messages[1], supersedes=ledger.records[0].fact_id)
        ledger = apply_fact_updates(ledger, [correction], messages)
        replay = apply_fact_updates(ledger.model_dump(), [correction], messages)
        self.assertEqual(replay.model_dump(), ledger.model_dump())

    def test_replaying_old_original_does_not_reactivate_superseded_fact(self):
        messages = ["我的预算5000元", "更正，我的预算8000元"]
        original = update("5000", messages[0])
        ledger = apply_fact_updates(None, [original], messages)
        ledger = apply_fact_updates(ledger, [
            update("8000", messages[1], supersedes=ledger.records[0].fact_id),
        ], messages)
        replay = apply_fact_updates(ledger, [original], messages)
        self.assertEqual(len(replay.records), 2)
        self.assertEqual(confirmed_budget(replay, "self"), Decimal("8000"))

    def test_identical_fact_replay_preserves_server_identity(self):
        messages = ["我预算5000元"]
        fact = update("5千", messages[0])
        first = apply_fact_updates(None, [fact, fact], messages)
        replay = apply_fact_updates(first, [fact], messages + messages)
        self.assertEqual(len(first.records), 1)
        self.assertEqual(replay.model_dump(), first.model_dump())
        self.assertNotIn("fact_id", fact.model_dump())

    def test_uncertain_budget_never_becomes_confirmed_by_repetition(self):
        messages = ["我预算也许5000元，尚未确定"]
        fact = update("5000", messages[0], confirmed=False)
        ledger = apply_fact_updates(None, [fact, fact], messages)
        self.assertEqual(ledger.records[0].status, "uncertain")
        self.assertIsNone(confirmed_budget(ledger, "self"))
        self.assertIsNone(confirmed_budget(ledger, "mother"))
        self.assertIsNone(confirmed_budget(FactLedger(), "self"))

    def test_numeric_values_match_full_tokens_and_normalize_units(self):
        for source, value, want in [
            ("我预算1.2万元", "12000.00", "12000"),
            ("我预算8,500元", "8.5千", "8500"),
            ("我预算0.75万元", "7500", "7500"),
            ("我预算0元", "0.00", "0"),
        ]:
            with self.subTest(source=source):
                ledger = apply_fact_updates(None, [update(value, source)], [source])
                self.assertEqual(ledger.records[0].value, want)
                self.assertEqual(confirmed_budget(ledger, "self"), Decimal(want))

    def test_age_is_numeric_and_grounded_in_real_user_quote(self):
        source = "我30.5岁，预算6000元"
        ledger = apply_fact_updates(None, [
            update("30.50", source, field="age"),
        ], [source])
        self.assertEqual(ledger.records[0].value, "30.5")
        for value in ("31", "3", "6000"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                apply_fact_updates(None, [update(value, source, field="age")], [source])

    def test_fabricated_and_partial_numbers_are_rejected(self):
        for source, value in [("我预算5000元", "6000"), ("我预算15000元", "5000"),
                              ("我预算1.2万元", "1.2"), ("我预算5000元", "-5000")]:
            with self.subTest(source=source, value=value), self.assertRaises(ValueError):
                apply_fact_updates(None, [update(value, source)], [source])

    def test_age_cannot_be_repurposed_as_annual_budget(self):
        source = "我30岁，预算6000元"
        with self.assertRaises(ValueError):
            apply_fact_updates(None, [update("30", source)], [source])

    def test_explicit_monthly_amount_is_not_an_annual_budget(self):
        for source in ("我每月预算500元", "我月预算500元", "我预算500元/月",
                       "我 monthly budget 500元", "我 budget 500元 per month"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                apply_fact_updates(None, [update("500", source)], [source])

    def test_explicit_annual_amount_can_coexist_with_monthly_amount(self):
        for source in ("我每月预算500元，全年预算6000元", "我每月预算500元也就是每年预算6000元"):
            with self.subTest(source=source):
                ledger = apply_fact_updates(None, [update("6000", source)], [source])
                self.assertEqual(confirmed_budget(ledger, "self"), Decimal("6000"))
                with self.assertRaises(ValueError):
                    apply_fact_updates(None, [update("500", source)], [source])

    def test_age_does_not_treat_months_or_implausible_values_as_years(self):
        for source, value in (("我年龄131岁", "131"), ("我30个月", "30")):
            with self.subTest(source=source), self.assertRaises(ValueError):
                apply_fact_updates(None, [update(value, source, field="age")], [source])

    def test_nonfinite_decimal_and_scientific_notation_are_rejected(self):
        for value in ("NaN", "Infinity", "-Infinity", "1e3"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                apply_fact_updates(None, [update(value, f"我预算{value}元")], [f"我预算{value}元"])

    def test_exact_quote_must_come_from_user_message_list(self):
        for quote in ("我的预算5000元", "我预算 5000 元"):
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                apply_fact_updates(None, [update("5000", quote)], ["我还没有确定预算"])

    def test_source_list_rejects_assistant_or_tool_message_objects(self):
        with self.assertRaises(ValueError):
            apply_fact_updates(None, [update("5000", "我预算5000元")], [
                {"role": "assistant", "content": "我预算5000元"},
            ])

    def test_text_facts_must_be_literal_and_do_not_infer_health(self):
        source = "妈妈有高血压，职业是教师，希望覆盖医疗费用"
        ledger = apply_fact_updates(None, [
            update("妈妈有高血压", "妈妈有高血压", field="health_notes", subject="mother", label="妈妈"),
            update("教师", source, field="occupation", subject="mother", label="妈妈"),
            update("医疗费用", source, field="coverage_needs", subject="mother", label="妈妈"),
            update("妈妈", source, field="insured_person", subject="mother", label="妈妈"),
        ], [source])
        self.assertEqual(len(ledger.records), 4)
        with self.assertRaises(ValueError):
            apply_fact_updates(None, [update("身体健康", source, field="health_notes")], [source])

    def test_health_note_cannot_drop_a_quoted_negation(self):
        source = "我没有高血压"
        with self.assertRaises(ValueError):
            apply_fact_updates(None, [update("高血压", source, field="health_notes")], [source])
        ledger = apply_fact_updates(None, [
            update(source, source, field="health_notes"),
        ], [source])
        self.assertEqual(ledger.records[0].value, "我没有高血压")

    def test_health_notes_preserve_the_complete_original_assertion(self):
        for source, fragment in (("妈妈没有确诊糖尿病", "糖尿病"),
                                 ("妈妈没有患糖尿病", "糖尿病"),
                                 ("妈妈否认有糖尿病", "糖尿病"),
                                 ("妈妈 no diabetes", "diabetes")):
            with self.subTest(source=source):
                messages = ["妈妈预算5000元", source]
                ledger = apply_fact_updates(None, [
                    update("5000", messages[0], subject="mother", label="妈妈"),
                ], messages)
                for quote in (source, fragment):
                    with self.subTest(quote=quote), self.assertRaises(ValueError):
                        apply_fact_updates(ledger, [
                            update(fragment, quote, field="health_notes", subject="mother", label="妈妈"),
                        ], messages)
                preserved = apply_fact_updates(ledger, [
                    update(source, source, field="health_notes", subject="mother", label="妈妈"),
                ], messages)
                self.assertEqual(preserved.records[-1].value, source)

    def test_trimmed_health_quote_cannot_hide_negation_in_real_statement(self):
        messages = ["我职业是教师", "我没有高血压"]
        ledger = apply_fact_updates(None, [update("教师", messages[0], field="occupation")], messages)
        for quote in ("高血压", "有高血压"):
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                apply_fact_updates(ledger, [update(quote, quote, field="health_notes")], messages)

    def test_correction_cannot_cross_subjects_or_fields(self):
        messages = ["我预算5000元", "妈妈预算8000元，她55岁"]
        ledger = apply_fact_updates(None, [update("5000", messages[0])], messages)
        for candidate in (
            update("8000", messages[1], subject="mother", label="妈妈", supersedes=ledger.records[0].fact_id),
            update("55", messages[1], field="age", supersedes=ledger.records[0].fact_id),
        ):
            with self.subTest(field=candidate.field, subject=candidate.subject_id), self.assertRaises(ValueError):
                apply_fact_updates(ledger, [candidate], messages)

    def test_same_turn_revisions_are_conflicts_not_silent_replacements(self):
        messages = ["我预算5000元，或者8000元"]
        ledger = apply_fact_updates(None, [update("5000", "我预算5000元")], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [
                update("8000", "8000元", supersedes=ledger.records[0].fact_id),
            ], messages)
        conflict = apply_fact_updates(ledger, [update("8000", "8000元")], messages)
        self.assertEqual(len(active_fact_conflicts(conflict)), 2)

    def test_stale_quote_cannot_be_used_as_a_newer_correction(self):
        messages = ["我预算5000元", "我预算6000元", "我预算8000元"]
        ledger = apply_fact_updates(None, [update("5000", messages[0])], messages)
        ledger = apply_fact_updates(ledger, [
            update("8000", messages[2], supersedes=ledger.records[0].fact_id),
        ], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [
                update("6000", messages[1], supersedes=ledger.records[1].fact_id),
            ], messages)

    def test_correction_cannot_skip_a_more_recent_conflicting_fact(self):
        messages = ["我预算5000元", "我预算6000元", "我预算8000元"]
        ledger = apply_fact_updates(None, [update("5000", messages[0]), update("8000", messages[2])], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [
                update("6000", messages[1], supersedes=ledger.records[0].fact_id),
            ], messages)

    def test_ambiguous_correction_quote_and_unknown_target_are_rejected(self):
        messages = ["我预算5000元", "我预算8000元", "我预算8000元"]
        ledger = apply_fact_updates(None, [update("5000", messages[0])], messages)
        for target in (ledger.records[0].fact_id, "missing-fact"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                apply_fact_updates(ledger, [update("8000", messages[1], supersedes=target)], messages)

    def test_correcting_one_conflicting_record_does_not_erase_the_other(self):
        messages = ["我预算5000元", "我预算8000元", "更正预算5000元"]
        ledger = apply_fact_updates(None, [update("5000", messages[0]), update("8000", messages[1])], messages)
        ledger = apply_fact_updates(ledger, [
            update("5000", messages[2], supersedes=ledger.records[1].fact_id),
        ], messages)
        self.assertEqual([r.status for r in ledger.records], ["confirmed", "superseded", "confirmed"])
        self.assertEqual(confirmed_budget(ledger, "self"), Decimal("5000"))

    def test_untrusted_previous_source_index_is_revalidated(self):
        messages = ["我预算5000元"]
        ledger = apply_fact_updates(None, [update("5000", messages[0])], messages).model_dump()
        ledger["records"][0]["source_turn"] = 1
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [], messages)

    def test_original_dict_is_unchanged_even_when_later_batch_item_fails(self):
        messages = ["我预算5000元", "更正预算8000元"]
        ledger = apply_fact_updates(None, [update("5000", messages[0])], messages).model_dump()
        before = deepcopy(ledger)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [
                update("8000", messages[1], supersedes=ledger["records"][0]["fact_id"]),
                update("9000", "用户没说过的预算9000元"),
            ], messages)
        self.assertEqual(ledger, before)

    def test_extra_authority_fields_and_unsafe_subject_ids_are_rejected(self):
        base = update("5000", "我预算5000元").model_dump()
        for extra in ({"source_turn": 0}, {"fact_id": "forged"}, {"status": "confirmed"}):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                FactUpdate.model_validate({**base, **extra})
        for subject in ("../self", "self mom", "", "x" * 65):
            with self.subTest(subject=subject), self.assertRaises(ValidationError):
                FactUpdate.model_validate({**base, "subject_id": subject})

    def test_update_batch_and_ledger_history_are_bounded(self):
        with self.assertRaises(ValueError):
            apply_fact_updates(None, [update("5000", "我预算5000元")] * 25, ["我预算5000元"])
        messages = [f"被保人{i}预算5000元" for i in range(201)]
        ledger = FactLedger()
        for i in range(200):
            ledger = apply_fact_updates(ledger, [
                update("5000", messages[i], subject=f"person-{i}", label=f"被保人{i}"),
            ], messages)
        with self.assertRaises(ValueError):
            apply_fact_updates(ledger, [
                update("5000", messages[200], subject="person-200", label="被保人200"),
            ], messages)
        self.assertEqual(len(ledger.records), 200)

    def test_omitted_new_explicit_budget_is_pending(self):
        messages = ["我年预算3000元", "我年预算改为2000元"]
        ledger = apply_fact_updates(None, [update("3000", messages[0])], messages)
        before = ledger.model_dump()
        self.assertEqual(pending_budget_turns(ledger, messages, "self"), [1])
        self.assertEqual(ledger.model_dump(), before)
        self.assertEqual(confirmed_budget(ledger, "self"), Decimal("3000"))

    def test_continuing_without_new_numeric_budget_is_not_pending(self):
        messages = ["我年预算3000元", "继续原方案", "我30岁，预算不变", "预算尚未定，2027年再谈"]
        ledger = apply_fact_updates(None, [update("3000", messages[0])], messages)
        self.assertEqual(pending_budget_turns(ledger, messages, "self"), [])

    def test_other_persons_explicit_budget_does_not_block_self(self):
        messages = ["我年预算3000元", "妈妈年预算5000元"]
        ledger = apply_fact_updates(None, [update("3000", messages[0])], messages)
        self.assertEqual(pending_budget_turns(ledger, messages, "self"), [])

    def test_named_target_and_other_role_in_same_budget_turn_remain_pending(self):
        messages = ["张三预算3000元", "张三预算2000元，妈妈预算5000元"]
        ledger = apply_fact_updates(None, [update("3000", messages[0], label="张三")], messages)
        self.assertEqual(pending_budget_turns(ledger, messages, "self"), [1])

    def test_ambiguous_or_multiple_subject_budget_statement_is_pending(self):
        base = ["我预算3000元，妈妈预算5000元"]
        ledger = apply_fact_updates(None, [update("3000", "我预算3000元"),
            update("5000", "妈妈预算5000元", subject="mother", label="妈妈")], base)
        for source in ("预算改为2000元", "我预算2000元，妈妈预算6000元"):
            with self.subTest(source=source):
                self.assertEqual(pending_budget_turns(ledger, base + [source], "self"), [1])

    def test_later_sourced_reconfirmation_clears_older_pending_budget(self):
        messages = ["我年预算3000元", "我年预算改为2000元", "我确认年预算仍为3000元"]
        ledger = apply_fact_updates(None, [update("3000", messages[0])], messages)
        ledger = apply_fact_updates(ledger, [update("3000", messages[2])], messages)
        self.assertEqual(pending_budget_turns(ledger, messages, "self"), [])

    def test_explicit_monthly_or_english_budget_also_requires_processing(self):
        for source in ("我每月预算500元", "我 annual budget is 2000元"):
            with self.subTest(source=source):
                messages = ["我年预算3000元", source]
                ledger = apply_fact_updates(None, [update("3000", messages[0])], messages)
                self.assertEqual(pending_budget_turns(ledger, messages, "self"), [1])


if __name__ == "__main__":
    unittest.main()
