import assert from 'node:assert/strict';
import test from 'node:test';

import { attachInfoToLastAssistantMessage, hasMessageContent, normalizeAdditionalInfo } from '../src/additionalInfo.ts';

const ticket = {
  id: 'ticket-123', thread_id: 'thread-456', category: 'claim', reason: '申请理赔帮助',
  contact_name: '张女士', contact_phone: '138****5678', policy_no: '****1234',
  preferred_time: '明天下午', status: 'open',
  created_at: '2026-12-01T10:00:00Z', updated_at: '2026-12-01T10:00:00Z',
};

test('a singular handoff ticket event becomes a ticket card without clause sources', () => {
  assert.deepEqual(normalizeAdditionalInfo({ handoff_ticket: ticket }), [
    { type: 'handoff_ticket', ticket },
  ]);
});

test('handoff events preserve other wrapped information and genuine loose clause sources', () => {
  const info = normalizeAdditionalInfo({ handoff_ticket: ticket, S1: { content: '真实条款', clause_name: '条款A' } });
  assert.deepEqual(info, [
    { type: 'handoff_ticket', ticket },
    { type: 'clause_sources', sources: [{ source_id: 'S1', content: '真实条款', clause_name: '条款A' }] },
  ]);
});

test('malformed handoff events are ignored instead of rendered as clause sources', () => {
  for (const handoff_ticket of [null, 'bad', {}, { ...ticket, id: '' }]) {
    assert.deepEqual(normalizeAdditionalInfo({ handoff_ticket }), []);
  }
});

test('replayed ticket events update one card instead of duplicating it', () => {
  const messages = [{ role: 'assistant', content: '工单已提交', additionalInfo: [{ type: 'handoff_ticket', ticket }] }];
  const updated = { ...ticket, preferred_time: '周五下午' };
  assert.deepEqual(attachInfoToLastAssistantMessage(messages, [{ type: 'handoff_ticket', ticket: updated }]), [
    { role: 'assistant', content: '工单已提交', additionalInfo: [{ type: 'handoff_ticket', ticket: updated }] },
  ]);
});

test('a workflow stage is a progress record rather than a loose clause source', () => {
  const stage = { stage: 'research', status: 'running', message: '正在核验产品资料' };
  assert.deepEqual(normalizeAdditionalInfo({ workflow_stage: stage }), [
    { type: 'workflow_stages', stages: [stage] },
  ]);
});

test('workflow progress keeps sources, products and handoff details in the same event', () => {
  const stage = { stage: 'review', status: 'completed', message: '方案复核完成' };
  const info = normalizeAdditionalInfo({
    workflow_stage: stage,
    plan_items: [{ product_id: 8, name: '医疗险' }],
    handoff_ticket: ticket,
    S1: { content: '真实条款' },
  });
  assert.deepEqual(info, [
    { type: 'products', title: '推荐方案产品', products: [{ product_id: 8, name: '医疗险' }] },
    { type: 'handoff_ticket', ticket },
    { type: 'workflow_stages', stages: [stage] },
    { type: 'clause_sources', sources: [{ source_id: 'S1', content: '真实条款' }] },
  ]);
});

test('successive progress events merge without replacing other information or replaying identical updates', () => {
  const research = { stage: 'research', status: 'running', message: '正在核验产品资料' };
  const reviewed = { stage: 'review', status: 'completed', message: '方案复核完成' };
  const original = [{
    role: 'assistant', content: '',
    additionalInfo: normalizeAdditionalInfo({
      workflow_stage: research, plan_items: [{ product_id: 8 }], handoff_ticket: ticket,
      S1: { content: '来源' },
    }),
  }];
  const before = structuredClone(original);
  const incoming = normalizeAdditionalInfo({ workflow_stage: reviewed });
  const merged = attachInfoToLastAssistantMessage(original, incoming);
  const replayed = attachInfoToLastAssistantMessage(merged, incoming);
  assert.deepEqual(replayed[0].additionalInfo.find((item) => item.type === 'workflow_stages'), {
    type: 'workflow_stages', stages: [research, reviewed],
  });
  assert.equal(replayed[0].additionalInfo.filter((item) => item.type === 'products').length, 1);
  assert.equal(replayed[0].additionalInfo.filter((item) => item.type === 'handoff_ticket').length, 1);
  assert.equal(replayed[0].additionalInfo.filter((item) => item.type === 'clause_sources').length, 1);
  assert.deepEqual(original, before);
});

test('history restores an ordered stage log and only exposes the public stage fields', () => {
  const research = { stage: 'research', status: 'completed', message: '资料核验完成' };
  const review = { stage: 'review', status: 'blocked', message: '需要补充投保信息' };
  assert.deepEqual(normalizeAdditionalInfo({ workflow_stages: [
    { ...research, reasoning: '不应展示的内部内容' }, review,
  ] }), [
    { type: 'workflow_stages', stages: [research, review] },
  ]);
});

test('malformed workflow stages are ignored without masquerading as sources', () => {
  for (const stage of [
    null, 'bad', {}, { stage: 'private_reasoning', status: 'running', message: '内部内容' },
    { stage: 'review', status: 'invented', message: '无效' },
    { stage: 'review', status: 'completed', message: '' },
  ]) {
    assert.deepEqual(normalizeAdditionalInfo({ workflow_stage: stage }), []);
  }
});

test('a stage-only assistant message survives confirmation cleanup without inventing answer text', () => {
  const info = normalizeAdditionalInfo({
    workflow_stage: { stage: 'awaiting_confirmation', status: 'completed', message: '请核对确认卡片' },
  });
  assert.equal(hasMessageContent({ content: '', additionalInfo: info }), true);
  assert.equal(hasMessageContent({ content: '', additionalInfo: [] }), false);
  assert.equal(hasMessageContent({ content: '真实回复' }), true);
});
