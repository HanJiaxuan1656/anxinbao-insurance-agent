import assert from 'node:assert/strict';
import test from 'node:test';

import {
  claimStatusColor,
  claimStatusLabel,
  formatDateOnly,
  formatMoney,
  formatPaymentFrequency,
  orderStatusColor,
  orderStatusLabel,
  parseProfileTab,
  policyStatusColor,
  policyStatusLabel,
  validateClaimDraft,
} from '../src/profileState.ts';

test('parseProfileTab 仅接收合法 tab，无效值回退 policies', () => {
  assert.equal(parseProfileTab(''), 'policies');
  assert.equal(parseProfileTab('?tab=orders'), 'orders');
  assert.equal(parseProfileTab('?tab=PLANS'), 'plans');
  assert.equal(parseProfileTab('?tab=claims'), 'claims');
  assert.equal(parseProfileTab('?tab=tickets'), 'tickets');
  assert.equal(parseProfileTab('?tab=TICKETS'), 'tickets');
  assert.equal(parseProfileTab('?tab=unknown'), 'policies');
});

test('保单、订单与理赔状态标签和颜色映射准确', () => {
  assert.equal(policyStatusLabel('active'), '保障中');
  assert.equal(policyStatusColor('active'), 'success');
  assert.equal(policyStatusLabel('expired'), '已到期');
  assert.equal(policyStatusLabel('custom'), 'custom');

  assert.equal(orderStatusLabel('completed'), '已完成');
  assert.equal(orderStatusColor('completed'), 'success');
  assert.equal(orderStatusLabel('pending_payment'), '待支付');
  assert.equal(orderStatusColor('pending_payment'), 'warning');

  assert.equal(claimStatusLabel('submitted'), '已提交');
  assert.equal(claimStatusColor('reviewing'), 'processing');
  assert.equal(claimStatusLabel('paid'), '已赔付');
  assert.equal(claimStatusColor('rejected'), 'error');
});

test('金额、日期和缴费频率格式化', () => {
  assert.equal(formatMoney(null), '—');
  assert.equal(formatMoney(''), '—');
  assert.equal(formatMoney(1200), '¥1,200.00');
  assert.equal(formatMoney('350.5'), '¥350.50');

  assert.equal(formatDateOnly(null), '—');
  assert.equal(formatDateOnly('2026-12-11T08:30:00Z'), '2026-12-11');

  assert.equal(formatPaymentFrequency('annual'), '年缴');
  assert.equal(formatPaymentFrequency('monthly'), '月缴');
  assert.equal(formatPaymentFrequency(null), '—');
});

test('validateClaimDraft 校验保单、金额格式与情况说明长度', () => {
  assert.equal(
    validateClaimDraft({ policyId: '', description: '住院治疗' }).error,
    '请选择需要理赔的保单',
  );
  assert.equal(
    validateClaimDraft({ policyId: 'p1', amount: '-10', description: '住院治疗' }).error,
    '申请理赔金额格式无效（最多保留两位小数）',
  );
  assert.equal(
    validateClaimDraft({ policyId: 'p1', amount: '12.345', description: '住院治疗' }).error,
    '申请理赔金额格式无效（最多保留两位小数）',
  );
  assert.equal(
    validateClaimDraft({ policyId: 'p1', amount: '', description: '短' }).error,
    '请填写至少 2 个字的理赔情况说明',
  );

  const ok = validateClaimDraft({
    policyId: 'p1',
    amount: '1500.50',
    description: '  急性阑尾炎住院治疗费用申请  ',
  });
  assert.equal(ok.error, null);
  assert.equal(ok.amount, 1500.5);
  assert.equal(ok.description, '急性阑尾炎住院治疗费用申请');

  const noAmount = validateClaimDraft({
    policyId: 'p1',
    amount: '  ',
    description: '门诊复查费用待核算',
  });
  assert.equal(noAmount.error, null);
  assert.equal(noAmount.amount, null);
});
