import assert from 'node:assert/strict';
import test from 'node:test';

import { ApiError, createOperatorTicketEvent, listOperatorTickets, streamChat, updateOperatorTicketStatus } from '../src/api.ts';
import { attachInfoToLastAssistantMessage, normalizeAdditionalInfo } from '../src/additionalInfo.ts';

test('SSE confirmation keeps the server draft version for the next decision', async (t) => {
  const interrupt = {
    draft_id: '0123456789abcdef0123456789abcdef',
    plan: { items: [] },
    confirm_info: '请确认当前方案',
    action: ['approve', 'reject', 'discard'],
  };
  t.mock.method(globalThis, 'fetch', async () => new Response(
    `event: interrupt\ndata: ${JSON.stringify(interrupt)}\n\nevent: done\ndata: {}\n\n`,
    { headers: { 'Content-Type': 'text/event-stream' } },
  ));
  let received;

  await streamChat(7, 'thread-1', { message: '生成方案' }, {
    onMessage() {},
    onInterrupt(value) { received = value; },
  });

  assert.deepEqual(received, interrupt);
});

test('a 200 stream ending before done is reported as an interrupted response', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => new Response(
    'event: message\ndata: "正在调整方案"\n\n',
    { headers: { 'Content-Type': 'text/event-stream' } },
  ));
  const chunks = [];

  await assert.rejects(
    streamChat(7, 'thread-1', { message: '调整预算' }, {
      onMessage(chunk) { chunks.push(chunk); },
    }),
    (error) => error instanceof ApiError && error.status === 502,
  );
  assert.deepEqual(chunks, ['正在调整方案']);
});

test('a deliberate abort stays an abort when the stream closes without done', async (t) => {
  const controller = new AbortController();
  t.mock.method(globalThis, 'fetch', async () => {
    controller.abort();
    return new Response('');
  });

  await assert.rejects(
    streamChat(7, 'thread-1', { message: '调整预算' }, { onMessage() {} }, controller.signal),
    (error) => error.name === 'AbortError',
  );
});

test('a pre-stream 409 keeps its refresh instruction available to the caller', async (t) => {
  t.mock.method(globalThis, 'fetch', async () => Response.json(
    { detail: '方案已更新，请刷新后确认最新方案' },
    { status: 409 },
  ));

  await assert.rejects(
    streamChat(7, 'thread-1', { decision: { action: 'approve', draft_id: 'old-draft' } }, {
      onMessage() { assert.fail('a rejected decision must not start a response'); },
    }),
    (error) => error instanceof ApiError && error.status === 409 && error.message.includes('刷新'),
  );
});

test('fragmented SSE stage updates merge with evidence and products without losing Chinese text', async (t) => {
  const stages = [
    { stage: 'research', status: 'running', message: '正在核验资料' },
    { stage: 'planning', status: 'running', message: '正在拟定方案' },
    { stage: 'awaiting_confirmation', status: 'completed', message: '请确认方案' },
  ];
  const events = [
    { workflow_stage: stages[0] },
    { 'ref-001': { content: '条款证据' } },
    { workflow_stage: stages[1], plan_items: [{ product_id: 8, name: '医疗险' }] },
    { workflow_stage: stages[2] },
  ];
  const bytes = new TextEncoder().encode(
    events.map((event) => `event: additional_info\ndata: ${JSON.stringify(event)}\n\n`).join('')
    + 'event: done\ndata: {}\n\n',
  );
  t.mock.method(globalThis, 'fetch', async () => new Response(new ReadableStream({
    start(controller) {
      for (let start = 0; start < bytes.length; start += 7) controller.enqueue(bytes.slice(start, start + 7));
      controller.close();
    },
  })));
  let messages = [{ role: 'assistant', content: '' }];
  await streamChat(7, 'thread-1', { message: '推荐方案' }, {
    onMessage() { assert.fail('stage updates must not be presented as an answer'); },
    onAdditionalInfo(raw) {
      messages = attachInfoToLastAssistantMessage(messages, normalizeAdditionalInfo(raw));
    },
  });
  assert.deepEqual(messages[0].additionalInfo.find((item) => item.type === 'workflow_stages'), {
    type: 'workflow_stages', stages,
  });
  assert.equal(messages[0].additionalInfo.find((item) => item.type === 'products').products[0].product_id, 8);
  assert.equal(messages[0].additionalInfo.find((item) => item.type === 'clause_sources').sources[0].source_id, 'ref-001');
});

test('operator ticket list sends the bearer token and selected status', async (t) => {
  let request;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    request = { url, init };
    return Response.json([]);
  });

  await listOperatorTickets('secret-token', 'open');

  assert.equal(request.url, '/api/v1/operator/human-tickets?status=open');
  assert.equal(request.init.headers.Authorization, 'Bearer secret-token');
});

test('operator ticket status update sends the selected lifecycle status', async (t) => {
  let request;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    request = { url, init };
    return Response.json({ id: 'ticket-1', status: 'in_progress' });
  });

  await updateOperatorTicketStatus('secret-token', 'ticket-1', 'in_progress');

  assert.equal(request.url, '/api/v1/operator/human-tickets/ticket-1');
  assert.equal(request.init.method, 'PATCH');
  assert.equal(request.init.headers.Authorization, 'Bearer secret-token');
  assert.deepEqual(JSON.parse(request.init.body), { status: 'in_progress' });
});

test('operator contact event sends outcome, note and follow-up time', async (t) => {
  let request;
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    request = { url, init };
    return Response.json({ id: 'ticket-1', status: 'in_progress', events: [] });
  });

  await createOperatorTicketEvent('secret-token', 'ticket-1', {
    outcome: 'contact_no_answer',
    note: '无人接听',
    follow_up_at: '2026-12-03T09:00:00+08:00',
  });

  assert.equal(request.url, '/api/v1/operator/human-tickets/ticket-1/events');
  assert.equal(request.init.method, 'POST');
  assert.equal(request.init.headers.Authorization, 'Bearer secret-token');
  assert.deepEqual(JSON.parse(request.init.body), {
    outcome: 'contact_no_answer',
    note: '无人接听',
    follow_up_at: '2026-12-03T09:00:00+08:00',
  });
});
