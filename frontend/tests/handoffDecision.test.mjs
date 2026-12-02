import assert from 'node:assert/strict';
import test from 'node:test';

import { buildHandoffDecision, hasHandoffDraftVersion } from '../src/handoffDecision.ts';
import { parseChatInterrupt } from '../src/api.ts';

const current = {
  type: 'human_handoff_confirmation',
  draft_id: 'abcdef0123456789abcdef0123456789',
  ticket: { category: 'claim', reason: '理赔材料需要人工协助', contact_phone: '138****5678' },
  confirm_info: '确认提交人工服务工单？',
  actions: ['approve', 'reject', 'discard'],
};

for (const { action, feedback, expected } of [
  { action: 'approve', expected: { type: 'human_handoff_confirmation', action: 'approve', draft_id: 'abcdef0123456789abcdef0123456789' } },
  { action: 'reject', feedback: '  改为明天下午联系  ', expected: { type: 'human_handoff_confirmation', action: 'reject', draft_id: 'abcdef0123456789abcdef0123456789', feedback: '改为明天下午联系' } },
  { action: 'discard', expected: { type: 'human_handoff_confirmation', action: 'discard', draft_id: 'abcdef0123456789abcdef0123456789' } },
]) {
  test(`handoff ${action} preserves the displayed draft and discriminator`, () => {
    assert.deepEqual(buildHandoffDecision(current, action, feedback), expected);
  });
}

test('rejecting a handoff requires meaningful feedback', () => {
  for (const feedback of [undefined, '', '   ']) {
    assert.throws(() => buildHandoffDecision(current, 'reject', feedback), /填写.*修改/);
  }
});

test('legacy and malformed handoff versions cannot submit a decision', () => {
  for (const draft_id of [undefined, '', '  ', 'stale']) {
    const legacy = { ...current, draft_id };
    assert.equal(hasHandoffDraftVersion(legacy), false);
    for (const action of ['approve', 'reject', 'discard']) {
      assert.throws(() => buildHandoffDecision(legacy, action, '修改时间'), /重新生成/);
    }
  }
});

test('a handoff cannot submit an action absent from the current card', () => {
  assert.throws(() => buildHandoffDecision({ ...current, actions: ['reject'] }, 'approve'), /不支持此操作/);
});

test('SSE and restored history retain handoff type, version and masked ticket', () => {
  assert.deepEqual(parseChatInterrupt(JSON.stringify([current])), current);
  assert.deepEqual(parseChatInterrupt(current), current);
});

test('legacy plan history still parses with its existing actions', () => {
  const plan = { plan: { items: [] }, confirm_info: '旧方案', action: ['reject'] };
  assert.deepEqual(parseChatInterrupt(plan), plan);
});

test('unknown interrupt types and malformed tickets cannot become plan cards', () => {
  assert.equal(parseChatInterrupt({ ...current, type: 'other', plan: {} }), null);
  assert.equal(parseChatInterrupt({ ...current, ticket: null }), null);
});
