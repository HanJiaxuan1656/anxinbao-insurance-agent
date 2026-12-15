import assert from 'node:assert/strict';
import test from 'node:test';

import {
  AGENT_CLAIM_STATUS_OPTIONS,
  filterAgentClaims,
  getAllowedClaimNextStatuses,
  isAgentClaimStatus,
  validateAgentClaimUpdate,
} from '../src/agentClaimState.ts';
import type { AgentClaim } from '../src/types.ts';

function sampleClaim(status: string, id: string, amount: string | null = '1200.00'): AgentClaim {
  return {
    id,
    user_id: 1,
    username: 'alice',
    display_name: '林小安',
    policy_id: 'policy-1',
    policy_number: 'POL-2026-0001',
    product_id: 6,
    product_name: '众安尊享e生百万医疗险2026版',
    insurer: '众安保险',
    claim_number: `CLM-${id}`,
    claim_type: 'medical',
    amount,
    requested_amount: amount,
    approved_amount: null,
    description: '急性阑尾炎住院治疗',
    status,
    review_note: null,
    submitted_at: '2026-12-10T10:00:00Z',
    reviewed_at: null,
    updated_at: '2026-12-10T10:00:00Z',
  };
}

test('五种理赔状态与允许流转边界准确', () => {
  assert.deepEqual(
    AGENT_CLAIM_STATUS_OPTIONS.map((item) => item.value),
    ['submitted', 'reviewing', 'approved', 'rejected', 'paid'],
  );
  assert.equal(isAgentClaimStatus('reviewing'), true);
  assert.equal(isAgentClaimStatus('bogus'), false);
  assert.deepEqual(getAllowedClaimNextStatuses('submitted'), [
    'submitted',
    'reviewing',
    'approved',
    'rejected',
  ]);
  assert.deepEqual(getAllowedClaimNextStatuses('approved'), [
    'approved',
    'reviewing',
    'paid',
  ]);
  assert.deepEqual(getAllowedClaimNextStatuses('rejected'), ['rejected', 'reviewing']);
  assert.deepEqual(getAllowedClaimNextStatuses('paid'), []);
});

test('理赔案件状态筛选准确', () => {
  const claims = [
    sampleClaim('submitted', 'c1'),
    sampleClaim('reviewing', 'c2'),
    sampleClaim('paid', 'c3'),
  ];
  assert.equal(filterAgentClaims(claims, 'all').length, 3);
  assert.deepEqual(
    filterAgentClaims(claims, 'reviewing').map((item) => item.id),
    ['c2'],
  );
});

test('理赔审核校验：驳回必填原因、通过/赔付必填金额、终态不可改', () => {
  assert.equal(
    validateAgentClaimUpdate({
      currentStatus: 'submitted',
      nextStatus: 'rejected',
      amountInput: '500',
      reviewNote: '   ',
    }).error,
    '驳回理赔申请时必须填写审核说明/驳回原因',
  );

  assert.equal(
    validateAgentClaimUpdate({
      currentStatus: 'reviewing',
      nextStatus: 'approved',
      amountInput: '',
      reviewNote: '材料齐全',
      approvedAmount: null,
    }).error,
    '审核通过或完成赔付时，请填写核定赔付金额',
  );

  assert.equal(
    validateAgentClaimUpdate({
      currentStatus: 'reviewing',
      nextStatus: 'approved',
      amountInput: '12.345',
      reviewNote: '',
    }).error,
    '核定金额格式无效（最多保留两位小数）',
  );

  assert.equal(
    validateAgentClaimUpdate({
      currentStatus: 'paid',
      nextStatus: 'reviewing',
      amountInput: '1200',
      reviewNote: '尝试回退',
    }).error,
    '已赔付案件为终态，不可再修改状态',
  );

  assert.equal(
    validateAgentClaimUpdate({
      currentStatus: 'submitted',
      nextStatus: 'paid',
      amountInput: '1200',
      reviewNote: '',
    }).error,
    '当前状态不支持变更为所选目标状态',
  );

  const ok = validateAgentClaimUpdate({
    currentStatus: 'reviewing',
    nextStatus: 'approved',
    amountInput: '1580.50',
    reviewNote: '  材料核验无误  ',
  });
  assert.equal(ok.error, null);
  assert.equal(ok.amount, 1580.5);
  assert.equal(ok.reviewNote, '材料核验无误');
});

test('申请金额不代替核定，赔付只能使用已通过的金额', () => {
  const base = { currentStatus: 'reviewing', nextStatus: 'approved', amountInput: '', reviewNote: '', existingAmount: '1200.00' };
  assert.match(validateAgentClaimUpdate(base).error ?? '', /核定/);
  const paid = { ...base, currentStatus: 'approved', nextStatus: 'paid', approvedAmount: '860.50' };
  assert.match(validateAgentClaimUpdate({ ...paid, amountInput: '900' }).error ?? '', /一致/);
  assert.equal(validateAgentClaimUpdate(paid).amount, 860.5);
  assert.equal(validateAgentClaimUpdate({ ...paid, approvedAmount: '0.00' }).amount, 0);
  assert.match(validateAgentClaimUpdate({ ...paid, approvedAmount: null }).error ?? '', /核定/);
  assert.equal(validateAgentClaimUpdate({ ...paid, nextStatus: 'reviewing', amountInput: '860.50' }).amount, null);
});
