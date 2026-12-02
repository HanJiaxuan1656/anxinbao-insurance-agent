import assert from 'node:assert/strict';
import test from 'node:test';

import { buildPlanDecision, hasDraftVersion } from '../src/planDecision.ts';

const current = {
  draft_id: '0123456789abcdef0123456789abcdef',
  plan: { items: [] },
  confirm_info: '请确认当前方案',
  action: ['approve', 'reject', 'discard'],
};

for (const { action, reason, expected } of [
  { action: 'approve', expected: { action: 'approve', draft_id: '0123456789abcdef0123456789abcdef' } },
  { action: 'reject', reason: '  降低预算  ', expected: { action: 'reject', draft_id: '0123456789abcdef0123456789abcdef', reject_reason: '降低预算' } },
  { action: 'discard', expected: { action: 'discard', draft_id: '0123456789abcdef0123456789abcdef' } },
]) {
  test(`${action} submits the exact version of the displayed draft`, () => {
    assert.deepEqual(buildPlanDecision(current, action, reason), expected);
  });
}

for (const action of ['approve', 'reject', 'discard']) {
  test(`a legacy confirmation cannot submit ${action}`, () => {
    const legacy = { plan: {}, confirm_info: '旧版方案', action: ['approve', 'reject', 'discard'] };
    assert.equal(hasDraftVersion(legacy), false);
    assert.throws(() => buildPlanDecision(legacy, action, '调整预算'), /重新生成/);
  });
}

test('an empty version cannot be treated as a current draft', () => {
  assert.equal(hasDraftVersion({ ...current, draft_id: '   ' }), false);
  assert.throws(() => buildPlanDecision({ ...current, draft_id: '' }, 'approve'), /重新生成/);
});

test('a decision not offered by the current card is rejected', () => {
  assert.throws(
    () => buildPlanDecision({ ...current, action: ['reject'] }, 'approve'),
    /不支持此操作/,
  );
});
