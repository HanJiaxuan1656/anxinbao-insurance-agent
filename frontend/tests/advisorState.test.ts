import assert from 'node:assert/strict';
import test from 'node:test';

import {
  attachInfoToLastAssistantMessage,
  normalizeAdditionalInfo,
} from '../src/additionalInfo.ts';
import {
  HANDOFF_CATEGORIES,
  buildDecisionSubmission,
  canDeleteInsurancePlan,
  getPlanDeleteDisabledReason,
  getVisiblePendingInterrupt,
  handoffCategoryOptions,
  insurancePlanStatusColor,
  insurancePlanStatusLabel,
  isClaimInterrupt,
  isHandoffInterrupt,
  normalizeClaimDraftForm,
  normalizeHandoffDraftForm,
  parseSseErrorPayload,
  rollbackFailedDecision,
  shouldAcceptHistoryResult,
  validateClaimDraftForm,
  validateHandoffDraftForm,
} from '../src/advisorState.ts';
import type {
  ChatMessage,
  ClaimInterrupt,
  HandoffInterrupt,
  InsurancePlan,
  PendingInterrupt,
} from '../src/types.ts';

function samplePending(threadId: string, draftId = 'draft-1'): PendingInterrupt {
  return {
    threadId,
    interrupt: {
      draft_id: draftId,
      plan: { plan_name: '保障方案', items: [] },
      confirm_info: '是否确认保存？',
      action: ['approve', 'reject', 'discard'],
    },
  };
}

function sampleHandoffInterrupt(): HandoffInterrupt {
  return {
    interrupt_type: 'handoff_confirm',
    draft_id: 'draft-h1',
    ticket: {
      category: '理赔咨询',
      reason: '住院理赔材料不清楚',
      contact_name: '张三',
      contact_phone: '13800138000',
      policy_no: null,
      preferred_time: null,
    },
    confirm_info: '请确认人工服务工单信息',
    action: ['approve', 'discard'],
  };
}

function sampleHandoffPending(threadId: string): PendingInterrupt {
  return { threadId, interrupt: sampleHandoffInterrupt() };
}

test('切换会话后旧确认卡对新会话不可见，防止误提交到新会话', () => {
  const pendingFromA = samplePending('thread-A', 'draft-A');
  assert.equal(getVisiblePendingInterrupt(pendingFromA, 'thread-A'), pendingFromA);
  assert.equal(getVisiblePendingInterrupt(pendingFromA, 'thread-B'), null);
  assert.equal(getVisiblePendingInterrupt(pendingFromA, null), null);
});

test('过期或非当前会话的历史响应会被拦截，避免覆盖刚发送的新消息', () => {
  assert.equal(
    shouldAcceptHistoryResult({
      requestSeq: 2,
      currentSeq: 2,
      threadId: 'thread-B',
      activeThreadId: 'thread-B',
      aborted: false,
    }),
    true,
  );
  assert.equal(
    shouldAcceptHistoryResult({
      requestSeq: 1,
      currentSeq: 2,
      threadId: 'thread-A',
      activeThreadId: 'thread-B',
      aborted: false,
    }),
    false,
  );
  assert.equal(
    shouldAcceptHistoryResult({
      requestSeq: 2,
      currentSeq: 2,
      threadId: 'thread-A',
      activeThreadId: 'thread-B',
      aborted: false,
    }),
    false,
  );
  assert.equal(
    shouldAcceptHistoryResult({
      requestSeq: 2,
      currentSeq: 2,
      threadId: 'thread-B',
      activeThreadId: 'thread-B',
      aborted: true,
    }),
    false,
  );
});

test('构建决策请求时携带草稿 draft_id', () => {
  const pending = samplePending('thread-A', 'draft-123');
  const approved = buildDecisionSubmission('approve', pending);
  assert.deepEqual(approved.decision, { action: 'approve', draft_id: 'draft-123' });
  assert.equal(approved.userText, '确认保存保险方案');

  const rejected = buildDecisionSubmission('reject', pending, '增加意外险');
  assert.deepEqual(rejected.decision, {
    action: 'reject',
    reject_reason: '增加意外险',
    draft_id: 'draft-123',
  });
});

test('确认提交网络失败时撤回乐观占位并恢复确认卡；409 过期草稿仅撤回占位不恢复卡片', () => {
  const pending = samplePending('thread-A', 'draft-123');
  const history: ChatMessage[] = [{ role: 'user', content: '推荐方案' }];
  const withOptimistic: ChatMessage[] = [
    ...history,
    { role: 'user', content: '确认保存保险方案' },
    { role: 'assistant', content: '' },
  ];

  const networkFailed = rollbackFailedDecision({
    messages: withOptimistic,
    pendingToRestore: pending,
    optimisticUserText: '确认保存保险方案',
    receivedResponse: false,
    isStaleDraft: false,
  });
  assert.deepEqual(networkFailed.messages, history);
  assert.equal(networkFailed.pendingInterrupt, pending);

  const staleDraft = rollbackFailedDecision({
    messages: withOptimistic,
    pendingToRestore: pending,
    optimisticUserText: '确认保存保险方案',
    receivedResponse: false,
    isStaleDraft: true,
  });
  assert.deepEqual(staleDraft.messages, history);
  assert.equal(staleDraft.pendingInterrupt, null);

  const partialStream: ChatMessage[] = [
    ...history,
    { role: 'user', content: '继续调整方案，调整方向：加预算' },
    { role: 'assistant', content: '正在重新为您推荐' },
  ];
  const afterPartial = rollbackFailedDecision({
    messages: partialStream,
    pendingToRestore: pending,
    optimisticUserText: '继续调整方案，调整方向：加预算',
    receivedResponse: true,
    isStaleDraft: false,
  });
  assert.deepEqual(afterPartial.messages, partialStream);
  assert.equal(afterPartial.pendingInterrupt, null);
});

test('同轮多次收到候选产品时合并去重而不覆盖前一批产品', () => {
  let messages: ChatMessage[] = [{ role: 'assistant', content: '推荐产品' }];
  messages = attachInfoToLastAssistantMessage(
    messages,
    normalizeAdditionalInfo({ candidate_products: [{ id: 1, name: '医疗险A' }] }),
  );
  messages = attachInfoToLastAssistantMessage(
    messages,
    normalizeAdditionalInfo({
      candidate_products: [
        { id: 2, name: '重疾险B' },
        { id: 1, name: '医疗险A-更新' },
      ],
    }),
  );

  const group = messages[0].additionalInfo?.find((item) => item.type === 'products');
  assert.ok(group && group.type === 'products');
  assert.deepEqual(
    group.products.map((item) => [item.id, item.name]),
    [
      [1, '医疗险A-更新'],
      [2, '重疾险B'],
    ],
  );
});

test('转人工中断可被识别，方案中断不会被误判', () => {
  assert.equal(isHandoffInterrupt(sampleHandoffInterrupt()), true);
  assert.equal(isHandoffInterrupt(samplePending('thread-A').interrupt), false);
  assert.equal(HANDOFF_CATEGORIES.length, 6);
  assert.ok(HANDOFF_CATEGORIES.includes('理赔咨询'));
  assert.deepEqual(handoffCategoryOptions('理赔咨询'), [...HANDOFF_CATEGORIES]);
  assert.deepEqual(handoffCategoryOptions('退保咨询'), ['退保咨询', ...HANDOFF_CATEGORIES]);
});

test('工单表单规范化去掉首尾空白并把空可选项转为 null', () => {
  assert.deepEqual(
    normalizeHandoffDraftForm({
      category: '  理赔咨询  ',
      reason: '  需要协助  ',
      contact_name: '  张三 ',
      contact_phone: ' 13800138000 ',
      policy_no: '  ',
      preferred_time: '',
    }),
    {
      category: '理赔咨询',
      reason: '需要协助',
      contact_name: '张三',
      contact_phone: '13800138000',
      policy_no: null,
      preferred_time: null,
    },
  );
});

test('工单表单校验拦截缺失姓名、非法电话与非法保单号', () => {
  const ticket = sampleHandoffInterrupt().ticket;
  assert.equal(validateHandoffDraftForm(ticket), null);
  assert.match(validateHandoffDraftForm({ ...ticket, contact_phone: 'abc' }) ?? '', /联系电话/);
  assert.match(validateHandoffDraftForm({ ...ticket, contact_name: ' ' }) ?? '', /联系姓名/);
  assert.match(validateHandoffDraftForm({ ...ticket, policy_no: '中文保单号' }) ?? '', /保单号/);
  assert.match(validateHandoffDraftForm({ ...ticket, reason: '' }) ?? '', /遇到的问题/);
});

test('转人工决策：approve 携带规范化 payload，discard 不带 payload', () => {
  const pending = sampleHandoffPending('thread-A');
  const payload = {
    ...sampleHandoffInterrupt().ticket,
    contact_phone: '13900139000',
    policy_no: '',
  };

  const approved = buildDecisionSubmission('approve', pending, undefined, payload);
  assert.deepEqual(approved.decision, {
    action: 'approve',
    payload: { ...payload, policy_no: null },
    draft_id: 'draft-h1',
  });
  assert.equal(approved.userText, '确认提交人工服务工单');

  const discarded = buildDecisionSubmission('discard', pending, undefined, payload);
  assert.deepEqual(discarded.decision, { action: 'discard', draft_id: 'draft-h1' });
  assert.equal(discarded.userText, '暂不提交人工服务工单');
});

test('SSE error 事件解析透传合法 4xx/5xx 状态码，非法或缺失时回退 500', () => {
  assert.deepEqual(
    parseSseErrorPayload(
      JSON.stringify({
        status: 409,
        code: 'STALE_INTERRUPT_DRAFT',
        message: '确认信息已更新',
      }),
    ),
    {
      status: 409,
      code: 'STALE_INTERRUPT_DRAFT',
      message: '确认信息已更新',
    },
  );
  assert.deepEqual(
    parseSseErrorPayload(
      JSON.stringify({ status: 200, code: 'WEIRD', message: '异常' }),
    ),
    { status: 500, code: 'WEIRD', message: '异常' },
  );
  assert.deepEqual(parseSseErrorPayload('plain failure'), {
    status: 500,
    code: undefined,
    message: 'plain failure',
  });
});

function samplePlan(
  status: string,
  itemStatuses: string[],
): Pick<InsurancePlan, 'status' | 'items'> {
  return {
    status,
    items: itemStatuses.map((itemStatus, index) => ({
      id: `item-${index}`,
      product_id: index + 1,
      product_name: `产品${index + 1}`,
      category: 'medical',
      image_url: null,
      priority: index + 1,
      recommendation_reason: null,
      annual_premium_budget: 1000,
      status: itemStatus,
    })),
  };
}

test('保险方案状态标签与颜色映射准确', () => {
  assert.equal(insurancePlanStatusLabel('uninsured'), '未投保');
  assert.equal(insurancePlanStatusLabel('applying'), '投保中');
  assert.equal(insurancePlanStatusLabel('insured'), '已投保');
  assert.equal(insurancePlanStatusLabel('custom'), 'custom');

  assert.equal(insurancePlanStatusColor('uninsured'), 'default');
  assert.equal(insurancePlanStatusColor('applying'), 'processing');
  assert.equal(insurancePlanStatusColor('insured'), 'success');
});

test('仅全未投保方案允许删除，投保中或已投保方案不可删除', () => {
  const uninsured = samplePlan('uninsured', ['uninsured', 'uninsured']);
  assert.equal(canDeleteInsurancePlan(uninsured), true);
  assert.equal(getPlanDeleteDisabledReason(uninsured), null);

  const applying = samplePlan('applying', ['insured', 'uninsured']);
  assert.equal(canDeleteInsurancePlan(applying), false);
  assert.match(getPlanDeleteDisabledReason(applying) ?? '', /不可删除/);

  const pending = samplePlan('applying', ['applying', 'uninsured']);
  assert.equal(canDeleteInsurancePlan(pending), false);
  assert.match(getPlanDeleteDisabledReason(pending) ?? '', /待支付/);

  const insured = samplePlan('insured', ['insured']);
  assert.equal(canDeleteInsurancePlan(insured), false);

  // 防御边界：即使主方案状态异常为 uninsured，只要存在非 uninsured 明细也不允许删除
  const inconsistent = samplePlan('uninsured', ['uninsured', 'insured']);
  assert.equal(canDeleteInsurancePlan(inconsistent), false);
});

function sampleClaimInterrupt(): ClaimInterrupt {
  return {
    interrupt_type: 'claim_confirm',
    draft_id: 'draft-c1',
    claim: {
      policy_id: 'policy-123',
      amount: '1200.00',
      description: '急性阑尾炎住院理赔',
      policy_number: 'POL-2026-0001',
      product_name: '众安尊享e生百万医疗险2026版',
    },
    confirm_info: '请确认理赔申请信息',
    action: ['approve', 'discard'],
  };
}

test('理赔中断识别、表单规范化与校验及决策载荷构建', () => {
  const claimInterrupt = sampleClaimInterrupt();
  assert.equal(isClaimInterrupt(claimInterrupt), true);
  assert.equal(isHandoffInterrupt(claimInterrupt), false);

  const normalized = normalizeClaimDraftForm(claimInterrupt.claim);
  assert.deepEqual(normalized, {
    policy_id: 'policy-123',
    amount: '1200.00',
    description: '急性阑尾炎住院理赔',
  });

  const invalid = validateClaimDraftForm({
    policy_id: '',
    amount: '10.123',
    description: '太短',
  });
  assert.equal(invalid.error, '请选择需要理赔的保单');

  const invalidAmount = validateClaimDraftForm({
    policy_id: 'policy-123',
    amount: '10.123',
    description: '住院费用申请',
  });
  assert.equal(invalidAmount.error, '申请理赔金额格式无效（最多保留两位小数）');

  const valid = validateClaimDraftForm({
    policy_id: '  policy-123  ',
    amount: '  ',
    description: '  急性阑尾炎住院治疗  ',
  });
  assert.equal(valid.error, null);
  assert.deepEqual(valid.payload, {
    policy_id: 'policy-123',
    amount: null,
    description: '急性阑尾炎住院治疗',
  });

  const pending: PendingInterrupt = { threadId: 't-claim', interrupt: claimInterrupt };
  const approved = buildDecisionSubmission('approve', pending, undefined, undefined, valid.payload);
  assert.deepEqual(approved.decision, {
    action: 'approve',
    draft_id: 'draft-c1',
    payload: valid.payload,
  });
  assert.equal(approved.userText, '确认提交理赔申请');

  const discarded = buildDecisionSubmission('discard', pending);
  assert.deepEqual(discarded.decision, { action: 'discard', draft_id: 'draft-c1' });
  assert.equal(discarded.userText, '暂不提交理赔申请');
});

test('补报的出险时间按北京时间回填并带时区提交，清空时不复用原草稿时间', () => {
  const draft = normalizeClaimDraftForm({policy_id:'one', description:'住院', incident_at:'2024-02-29T17:22:15Z'});
  assert.equal(draft.incident_at, '2024-03-01T01:22:15');
  const submitted = validateClaimDraftForm(draft);
  assert.equal(submitted.payload?.incident_at, '2024-03-01T01:22:15+08:00');
  assert.equal(validateClaimDraftForm({...draft, incident_at:''}).payload?.incident_at, null);
});
