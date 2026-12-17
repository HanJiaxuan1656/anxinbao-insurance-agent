import assert from 'node:assert/strict';
import test from 'node:test';
import { componentHarness, jsonResponse } from './componentHarness.ts';

test('公开工作台不会预填构建环境中的后台密钥，手工输入验证后只写 sessionStorage', async () => {
  const requests = [];
  const app = componentHarness({
    env: { VITE_AGENT_TICKET_KEY: 'synthetic-build-secret' },
    fetch: async (url, init) => {
      requests.push({ url, key: init.headers['X-Agent-Key'] });
      return jsonResponse({ items: [], total: 0, page: 1, page_size: 20 });
    },
  });
  const { AgentTicketPage } = app.load('AgentTicketPage.tsx');
  let view;
  await app.renderer.act(async () => { view = app.renderer.create(app.React.createElement(AgentTicketPage)); });
  try {
    assert.equal(view.root.findByType('Input.Password').props.value, '');
    await app.renderer.act(async () => {
      view.root.findByType('Input.Password').props.onChange({ target: { value: 'hand-entered-secret' } });
    });
    await app.renderer.act(async () => { view.root.findByType('Input.Password').props.onPressEnter(); });
    assert.equal(requests[0].key, 'hand-entered-secret');
    assert.equal(app.storage.get('insurance-agent-ticket-key'), 'hand-entered-secret');
  } finally { app.renderer.act(() => view.unmount()); }
});

test('工作台仍复用当前标签页中已验证的手工密钥', async () => {
  const requests = [];
  const app = componentHarness({
    sessionStorage: { 'insurance-agent-ticket-key': 'stored-hand-entered-secret' },
    fetch: async (_url, init) => {
      requests.push(init.headers['X-Agent-Key']);
      return jsonResponse({ items: [], total: 0, page: 1, page_size: 20 });
    },
  });
  const { AgentTicketPage } = app.load('AgentTicketPage.tsx');
  let view;
  await app.renderer.act(async () => { view = app.renderer.create(app.React.createElement(AgentTicketPage)); });
  assert.deepEqual(requests, ['stored-hand-entered-secret']);
  app.renderer.act(() => view.unmount());
});
