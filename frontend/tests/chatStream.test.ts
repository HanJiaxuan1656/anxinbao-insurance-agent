import assert from 'node:assert/strict';
import test from 'node:test';
import { readChatEvents } from '../src/chatStream.ts';
import { decisionRecovery, withDraftEdits, buildDecisionSubmission } from '../src/advisorState.ts';
import type { PendingInterrupt } from '../src/types.ts';

function stream(input: string) {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const byte of new TextEncoder().encode(input)) controller.enqueue(Uint8Array.of(byte));
      controller.close();
    },
  });
}

test('跨字节分帧，保留中文与引用，识别后端 JSON 编码的结束事件与 replace 事件', async () => {
  const seen: Array<[string, string]> = [];
  await readChatEvents(
    stream(': ping\n\nevent: message\r\ndata: "中文"\r\n\nevent: replace\ndata: "纠偏正文"\n\nevent: done\ndata: "[DONE]"\n\n'),
    (event, data) => seen.push([event, data]),
  );
  assert.deepEqual(seen, [
    ['message', '"中文"'],
    ['replace', '"纠偏正文"'],
  ]);
});

test('空流、心跳、提前结束及缺少结束分隔的帧均不能报告成功', async () => {
  for (const input of ['', ': ping\n\n', 'event: message\ndata: "片段"\n\n', 'event: done\ndata: "[DONE]"']) {
    await assert.rejects(readChatEvents(stream(input), () => {}), /未完整接收/);
  }
  await assert.rejects(readChatEvents(stream('event: error\ndata: {}\n\n'), () => {
    throw new Error('业务失败');
  }), /业务失败/);
});

test('忙碌时保留编辑，失效时同步，未知结果不得自动重发', () => {
  assert.equal(decisionRecovery('CHAT_THREAD_BUSY'), 'restore');
  assert.equal(decisionRecovery('STALE_INTERRUPT_DRAFT'), 'stale');
  assert.equal(decisionRecovery('NO_PENDING_INTERRUPT'), 'stale');
  assert.equal(decisionRecovery(), 'sync');
  const pending: PendingInterrupt = { threadId: 't', interrupt: {
    interrupt_type: 'claim_confirm', draft_id: 'a', confirm_info: '', action: ['approve'],
    claim: { policy_id: 'p', description: '原说明' },
  }};
  const result = withDraftEdits(pending, undefined, { policy_id: 'p', description: '补充内容' });
  assert.ok('claim' in result.interrupt);
  assert.equal(result.interrupt.claim.description, '补充内容');
});

test('变更确认只提交操作与草稿标识，不从浏览器发送目标清单', () => {
  for (const operation of ['delete', 'update'] as const) {
    const pending: PendingInterrupt = { threadId: 't', interrupt: {
      interrupt_type: 'plan_confirm', draft_id: 'd', confirm_info: '', action: ['approve','discard'],
      plan: {}, change: { operation, targets: [{ id: 'p', plan_name: '方案', updated_at: 'v' }], protected_count: 0 },
    }};
    for (const action of ['approve', 'discard'] as const) {
      const result = buildDecisionSubmission(action, pending);
      assert.deepEqual(result.decision, { action, operation, draft_id: 'd' });
      assert.match(result.userText, operation === 'delete' ? /删除/ : /修改/);
    }
  }
});
