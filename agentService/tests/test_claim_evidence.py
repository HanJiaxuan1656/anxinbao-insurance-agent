"""Claim evidence is grounded in actual, product-scoped tool responses."""
import importlib
import hashlib
import json
import unittest
from types import SimpleNamespace
from uuid import UUID

from langchain_core.messages import AIMessage, ToolMessage
from pydantic import BaseModel, Field, ValidationError


class Finding(BaseModel):
    product_id: int
    statement: str
    source_ids: list[str]
    claim_id: str = ''
    claim_type: str = 'other'
    quotes: list[dict]


class Research(BaseModel):
    findings: list[Finding]


class Bundle(BaseModel):
    evidence_version: str = 'evidence-original'
    case_version: str = 'case-1'
    sources: dict[str, dict]
    result: Research
    products: list[dict] = Field(default_factory=list)


def finding(**updates):
    payload = dict(product_id=1, statement='等待期为90天', source_ids=['ref-1'],
                   claim_type='waiting_period', quotes=[{'source_id': 'ref-1', 'quote': '等待期为90天'}])
    payload.update(updates)
    return Finding(**payload)


def original_source(content, **updates):
    source = dict(product_id=1, clause_name='医疗条款', section_path=['等待期'], content=content,
                  chunk_id=str(UUID(int=1)), revision_id=str(UUID(int=101)),
                  source_sha256='a' * 64, page_number=1,
                  page_text_sha256=hashlib.sha256(content.encode('utf-8')).hexdigest(),
                  provenance_version='pdf_text_v1', extractor_version='pypdf:7.0.1')
    source.update(updates)
    return source


def sources():
    return {'ref-1': original_source('本合同等待期为90天，意外伤害无等待期。'),
            'ref-2': original_source('等待期为30天。', product_id=2, clause_name='其他产品',
                                     section_path=[], chunk_id=str(UUID(int=2)))}


def tool_messages(payload=None, *, product_id=1, status='success', name='query_product_clause', call_id='query-1'):
    payload = {'ref-1': sources()['ref-1']} if payload is None else payload
    return [AIMessage('', tool_calls=[{'name': name, 'args': {'product_id': product_id}, 'id': call_id}]),
            ToolMessage(json.dumps(payload, ensure_ascii=False), name=name, tool_call_id=call_id, status=status)]


class ClaimEvidenceTests(unittest.TestCase):
    def setUp(self):
        try:
            self.evidence = importlib.import_module('app.agents.evidence')
        except ImportError as error:
            self.fail(f'Claim-level evidence module is missing: {error}')

    def bundle(self, findings=None):
        validated = self.evidence.validate_findings([finding()] if findings is None else findings, sources())
        return Bundle(sources=sources(), result=Research(findings=validated))

    def proposal(self, bundle, **updates):
        item = bundle.result.findings[0]
        ref = dict(product_id=1, source_ids=['ref-1'], claim_ids=[item.claim_id])
        ref.update(updates)
        return SimpleNamespace(evidence_refs=[SimpleNamespace(**ref)])

    def report(self, bundle, *, decision='PASS', checks=None, issues=None):
        if checks is None:
            checks = [dict(claim_id=bundle.result.findings[0].claim_id, status='supported',
                           source_ids=['ref-1'], summary='已逐字核对等待期条款')]
        return SimpleNamespace(decision=decision, claim_checks=checks, issues=issues or [])

    def test_claim_ids_are_deterministic_canonical_and_do_not_mutate_inputs(self):
        original = finding()
        validated = self.evidence.validate_findings([original], sources())
        self.assertEqual(original.claim_id, '')
        self.assertIsNot(original, validated[0])
        self.assertRegex(validated[0].claim_id, r'^claim-[0-9a-f]{24,64}$')
        self.assertEqual(validated[0].claim_id, self.evidence.expected_claim_id(original))
        self.assertEqual(validated[0].claim_id, self.evidence.validate_findings(validated, sources())[0].claim_id)

    def test_different_claims_have_distinct_ids_and_malformed_or_replayed_ids_are_rejected(self):
        original = self.evidence.validate_findings([finding()], sources())[0]
        changed = finding(statement='意外伤害无等待期', quotes=[{'source_id': 'ref-1', 'quote': '意外伤害无等待期'}])
        self.assertNotEqual(original.claim_id, self.evidence.expected_claim_id(changed))
        for claim_id in ('claim-fake', 'supplied-id', original.claim_id):
            with self.subTest(claim_id=claim_id), self.assertRaises(ValueError):
                self.evidence.validate_findings([changed.model_copy(update={'claim_id': claim_id})], sources())

    def test_duplicate_claims_are_rejected_even_when_ids_were_omitted(self):
        with self.assertRaises(ValueError):
            self.evidence.validate_findings([finding(), finding()], sources())

    def test_each_quote_is_exact_contiguous_nonempty_source_text(self):
        for quote in ('等待期是90天', '等待期为90天意外伤害', '', '   '):
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                self.evidence.validate_findings([finding(quotes=[{'source_id': 'ref-1', 'quote': quote}])], sources())

    def test_findings_reject_unknown_cross_product_unquoted_and_duplicate_sources(self):
        cases = [dict(source_ids=['ref-missing']), dict(source_ids=['ref-2'], quotes=[{'source_id': 'ref-2', 'quote': '等待期为30天'}]),
                 dict(quotes=[]), dict(source_ids=['ref-1', 'ref-2']),
                 dict(quotes=[{'source_id': 'ref-2', 'quote': '等待期为30天'}]), dict(source_ids=['ref-1', 'ref-1'])]
        for changes in cases:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.evidence.validate_findings([finding(**changes)], sources())

    def test_evidence_payloads_forbid_unrecognized_fields_and_empty_source_sets(self):
        with self.assertRaises(ValidationError):
            self.evidence.EvidenceQuote(source_id='ref-1', quote='原文', invented=True)
        with self.assertRaises(ValidationError):
            self.evidence.ClaimCheck(claim_id='claim-1', status='supported', source_ids=[], summary='已查')
        with self.assertRaises(ValidationError):
            self.evidence.ClaimCheck(claim_id='claim-1', status='invented', source_ids=['ref-1'], summary='已查')

    def test_proposal_claims_must_exist_match_the_product_and_match_the_exact_source_union(self):
        bundle = self.bundle()
        self.evidence.validate_claim_refs(self.proposal(bundle), bundle)
        for changes in (dict(claim_ids=[]), dict(claim_ids=['claim-missing']), dict(product_id=2),
                        dict(source_ids=['ref-2']), dict(source_ids=['ref-1', 'ref-2']),
                        dict(claim_ids=[bundle.result.findings[0].claim_id] * 2)):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.evidence.validate_claim_refs(self.proposal(bundle, **changes), bundle)

    def test_proposal_can_link_multiple_claims_using_their_exact_source_union(self):
        second_source = original_source('保障住院医疗费用。')
        all_sources = {**sources(), 'ref-3': second_source}
        second = finding(statement='保障住院医疗费用', source_ids=['ref-3'], claim_type='coverage',
                         quotes=[{'source_id': 'ref-3', 'quote': '保障住院医疗费用'}])
        bundle = Bundle(sources=all_sources, result=Research(findings=self.evidence.validate_findings([finding(), second], all_sources)))
        proposal = self.proposal(bundle, source_ids=['ref-3', 'ref-1'], claim_ids=[item.claim_id for item in bundle.result.findings])
        self.evidence.validate_claim_refs(proposal, bundle)

    def test_original_page_snapshots_preserve_text_provenance_and_real_chunk_ids(self):
        raw = ' 保障<sup> 2 </sup>住院费用。\nＡ１２３，９０天。 '
        values = original_source(raw, chunk_id=str(UUID('12345678-1234-5678-1234-567812345678')),
                                 revision_id=UUID('abcdefab-1234-5678-1234-567812345678'))
        chunk = SimpleNamespace(**values)
        snapshot = self.evidence.source_snapshot(chunk)
        self.assertEqual(snapshot['content'], raw)
        self.assertEqual(snapshot['chunk_id'], '12345678-1234-5678-1234-567812345678')
        self.assertEqual(snapshot.get('revision_id'), 'abcdefab-1234-5678-1234-567812345678')
        self.assertRegex(snapshot['content_hash'], r'^[0-9a-f]{64}$')
        self.assertEqual(chunk.content, raw)
        for field in ('source_sha256', 'page_number', 'page_text_sha256', 'provenance_version', 'extractor_version'):
            self.assertEqual(snapshot[field], values[field])
        self.assertEqual(self.evidence.source_snapshot(snapshot), snapshot)
        self.assertNotIn('chunk_id', self.evidence.source_snapshot(SimpleNamespace(product_id=1, clause_name='', section_path=[], content='原文')))
        normalized = dict(snapshot, chunk_id='a different chunk', revision_id='a different revision', content_hash='untrusted')
        self.assertEqual(snapshot['content_hash'], self.evidence.source_content_hash(normalized))
        for changed in (dict(product_id=2), dict(clause_name='新条款'), dict(section_path=['除外']),
                        dict(source_sha256='b' * 64), dict(page_number=2),
                        dict(extractor_version='pypdf:future'), dict(provenance_version='pdf_text_future')):
            with self.subTest(changed=changed):
                self.assertNotEqual(snapshot['content_hash'], self.evidence.source_content_hash(dict(snapshot, **changed)))

    def test_missing_or_malformed_pdf_identity_cannot_support_findings_or_tool_sources(self):
        valid = sources()['ref-1']
        cases = [{key: value for key, value in valid.items() if key != field}
                 for field in ('chunk_id', 'revision_id', 'source_sha256', 'page_number',
                               'page_text_sha256', 'provenance_version', 'extractor_version')]
        cases += [dict(valid, **changes) for changes in (
            dict(page_number=True), dict(page_number=0), dict(page_number='1'),
            dict(source_sha256='wrong'), dict(page_text_sha256='0' * 64),
            dict(provenance_version='llm_summary'), dict(extractor_version='llm:1'),
        )]
        for invalid in cases:
            with self.subTest(source=invalid):
                with self.assertRaises(ValueError):
                    self.evidence.validate_findings([finding()], {'ref-1': invalid})
                self.assertEqual(self.evidence.collect_tool_sources(tool_messages({'ref-1': invalid})), {})

    def test_retrieval_text_never_substitutes_for_pdf_original_quote(self):
        raw = original_source('本合同等待期为30天。', retrieval_text='本合同等待期为90天。')
        with self.assertRaises(ValueError):
            self.evidence.validate_findings([finding()], {'ref-1': raw})

    def test_reviewer_unverified_addition_cannot_support_pass(self):
        bundle = self.bundle()
        legacy = {key: value for key, value in sources()['ref-1'].items()
                  if key not in ('source_sha256', 'page_number', 'page_text_sha256',
                                 'provenance_version', 'extractor_version')}
        report = self.report(bundle, checks=[dict(self.report(bundle).claim_checks[0], source_ids=['ref-legacy'])])
        with self.assertRaises(ValueError):
            self.evidence.merge_review_evidence(bundle, report, tool_messages({'ref-legacy': legacy}), self.proposal(bundle))

    def test_source_snapshot_normalizes_revision_uuid_without_changing_the_content_fingerprint(self):
        original = dict(sources()['ref-1'], chunk_id=str(UUID(int=1)),
                        revision_id='{ABCDEFAB-1234-5678-1234-567812345678}')
        snapshot = self.evidence.source_snapshot(original)
        self.assertEqual(snapshot.get('revision_id'), 'abcdefab-1234-5678-1234-567812345678')
        other = self.evidence.source_snapshot(dict(original, revision_id=UUID(int=9)))
        self.assertEqual(snapshot['content_hash'], other['content_hash'])
        self.assertEqual(original['revision_id'], '{ABCDEFAB-1234-5678-1234-567812345678}')
        for invalid in (None, '', 'not-a-uuid', 3):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.evidence.source_snapshot(dict(original, revision_id=invalid))

    def test_one_reference_cannot_silently_mix_revisions_with_identical_content(self):
        first = dict(sources()['ref-1'], chunk_id=str(UUID(int=1)), revision_id=str(UUID(int=9)))
        replacement = dict(first, revision_id=str(UUID(int=10)))
        messages = [*tool_messages({'ref-1': first}),
                    *tool_messages({'ref-1': replacement}, call_id='query-2')]
        with self.assertRaises(ValueError):
            self.evidence.collect_tool_sources(messages)
        bundle = self.bundle()
        bundle.sources['ref-1'] = first
        with self.assertRaises(ValueError):
            self.evidence.merge_review_evidence(
                bundle, self.report(bundle), tool_messages({'ref-1': replacement}), self.proposal(bundle),
            )

    def test_only_successful_actual_clause_calls_contribute_sources(self):
        valid = self.evidence.collect_tool_sources(tool_messages())
        self.assertEqual(set(valid), {'ref-1'})
        self.assertEqual(valid['ref-1']['product_id'], 1)
        self.assertEqual(valid['ref-1']['content'], sources()['ref-1']['content'])
        cases = [tool_messages(status='error'), tool_messages(product_id=2), tool_messages(name='research_products'),
                 tool_messages()[1:], [AIMessage(json.dumps({'sources': sources()}))],
                 tool_messages({'structured_response': {'sources': sources()}})]
        for messages in cases:
            with self.subTest(messages=messages):
                self.assertEqual(self.evidence.collect_tool_sources(messages), {})

    def test_tool_results_cannot_spoof_a_tool_name_or_replay_a_completed_call(self):
        messages = tool_messages()
        spoofed = messages[1].model_copy(update={'name': 'another_tool'})
        self.assertEqual(self.evidence.collect_tool_sources([messages[0], spoofed]), {})
        replay = ToolMessage(json.dumps({'ref-3': sources()['ref-1']}), name='query_product_clause', tool_call_id='query-1')
        self.assertNotIn('ref-3', self.evidence.collect_tool_sources([*messages, replay]))

    def test_reviewer_merges_real_sources_without_mutating_the_original_bundle(self):
        bundle = self.bundle()
        before = bundle.model_dump()
        report = self.report(bundle)
        merged = self.evidence.merge_review_evidence(bundle, report, tool_messages({'ref-3': sources()['ref-1']}), self.proposal(bundle))
        self.assertEqual(set(merged.sources), {'ref-1', 'ref-2', 'ref-3'})
        self.assertNotEqual(merged.evidence_version, bundle.evidence_version)
        self.assertRegex(merged.evidence_version, r'^[0-9a-f]{32}$')
        self.assertEqual(bundle.model_dump(), before)
        merged.sources['ref-1']['content'] = 'changed copy'
        self.assertEqual(bundle.model_dump(), before)

    def test_repeated_identical_sources_do_not_change_evidence_version(self):
        bundle = self.bundle()
        merged = self.evidence.merge_review_evidence(bundle, self.report(bundle), tool_messages(), self.proposal(bundle))
        self.assertEqual(merged.evidence_version, 'evidence-original')
        self.assertEqual(merged.sources, bundle.sources)

    def test_reviewer_cannot_replace_an_existing_source_id_with_changed_content(self):
        bundle = self.bundle()
        changed = original_source('等待期为30天。')
        with self.assertRaises(ValueError):
            self.evidence.merge_review_evidence(bundle, self.report(bundle), tool_messages({'ref-1': changed}), self.proposal(bundle))

    def test_all_review_issue_sources_must_come_from_actual_evidence_or_reviewer_tools(self):
        bundle = self.bundle()
        issue = SimpleNamespace(source_ids=['ref-forged'])
        with self.assertRaises(ValueError):
            self.evidence.merge_review_evidence(bundle, self.report(bundle, decision='RETURN', checks=[], issues=[issue]), [], self.proposal(bundle))
        issue = SimpleNamespace(source_ids=['ref-3'])
        merged = self.evidence.merge_review_evidence(bundle, self.report(bundle, decision='RETURN', checks=[], issues=[issue]),
                                                     tool_messages({'ref-3': sources()['ref-1']}), self.proposal(bundle))
        self.assertIn('ref-3', merged.sources)

    def test_pass_requires_exactly_one_supported_check_for_each_selected_claim(self):
        bundle = self.bundle()
        good = self.report(bundle).claim_checks[0]
        cases = [[], [good, good], [dict(good, claim_id='claim-forged')],
                 [dict(good, status='unsupported')], [dict(good, status='needs_info')],
                 [dict(good, source_ids=['ref-2'])], [dict(good, source_ids=['ref-forged'])]]
        for checks in cases:
            with self.subTest(checks=checks), self.assertRaises(ValueError):
                self.evidence.merge_review_evidence(bundle, self.report(bundle, checks=checks), [], self.proposal(bundle))

    def test_pass_only_requires_selected_claims_and_default_requires_all_claims(self):
        second = finding(statement='意外伤害无等待期', quotes=[{'source_id': 'ref-1', 'quote': '意外伤害无等待期'}])
        bundle = self.bundle([finding(), second])
        self.evidence.merge_review_evidence(bundle, self.report(bundle), [], self.proposal(bundle))
        with self.assertRaises(ValueError):
            self.evidence.merge_review_evidence(bundle, self.report(bundle), [])

    def test_return_allows_partial_checks_but_rejects_unknown_or_cross_product_checks(self):
        bundle = self.bundle()
        report = self.report(bundle, decision='RETURN', checks=[])
        self.evidence.merge_review_evidence(bundle, report, [], self.proposal(bundle))
        for changes in (dict(claim_id='claim-unknown'), dict(source_ids=['ref-2'])):
            check = dict(self.report(bundle).claim_checks[0], **changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.evidence.merge_review_evidence(bundle, self.report(bundle, decision='RETURN', checks=[check]), [], self.proposal(bundle))

    def test_pass_revalidates_original_quotes_instead_of_trusting_stored_claim_ids(self):
        bundle = self.bundle()
        bundle.sources['ref-1']['content'] = '已被替换的不同条款'
        with self.assertRaises(ValueError):
            self.evidence.merge_review_evidence(bundle, self.report(bundle), [], self.proposal(bundle))


if __name__ == '__main__':
    unittest.main()
