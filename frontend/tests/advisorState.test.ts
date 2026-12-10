import assert from 'node:assert/strict';
import test from 'node:test';

import {
  attachInfoToLastAssistantMessage,
  normalizeAdditionalInfo,
} from '../src/additionalInfo.ts';
import {
  buildDecisionSubmission,
  getVisiblePendingInterrupt,
  rollbackFailedDecision,
  shouldAcceptHistoryResult,
} from '../src/advisorState.ts';
import type { ChatMessage, PendingInterrupt } from '../src/types.ts';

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
