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

test('工作台优先使用 agent/admin 角色的 Bearer 登录态进入，免填共享密钥', async () => {
  const requests = [];
  const app = componentHarness({
    fetch: async (url, init) => {
      requests.push({
        url,
        auth: init.headers.Authorization,
        key: init.headers['X-Agent-Key'],
      });
      return jsonResponse({ items: [], total: 0, page: 1, page_size: 20 });
    },
  });
  const { AgentTicketPage } = app.load('AgentTicketPage.tsx');
  let view;
  await app.renderer.act(async () => {
    view = app.renderer.create(
      app.React.createElement(AgentTicketPage, {
        session: {
          accessToken: 'jwt-staff-token',
          user: { id: 10, username: 'staff1', email: 's@example.com', displayName: '客服小王', role: 'agent' },
        },
      }),
    );
  });
  try {
    assert.equal(requests.length, 1);
    assert.equal(requests[0].auth, 'Bearer jwt-staff-token');
    assert.equal(requests[0].key, undefined);
    assert.equal(view.root.findAllByType('Input.Password').length, 0);
  } finally {
    app.renderer.act(() => view.unmount());
  }
});

test('非客服角色登录访问工作台展示角色提示且不自动请求接口；生产默认不预填演示密码', async () => {
  let called = false;
  const app = componentHarness({
    fetch: async () => {
      called = true;
      return jsonResponse({ items: [], total: 0, page: 1, page_size: 20 });
    },
  });
  const { AgentTicketPage } = app.load('AgentTicketPage.tsx');
  let view;
  await app.renderer.act(async () => {
    view = app.renderer.create(
      app.React.createElement(AgentTicketPage, {
        session: {
          accessToken: 'jwt-user-token',
          user: { id: 20, username: 'buyer', email: 'b@example.com', displayName: '普通买家', role: 'user' },
        },
      }),
    );
  });
  try {
    assert.equal(called, false);
    assert.equal(view.root.findAllByType('Input.Password').length, 1);
  } finally {
    app.renderer.act(() => view.unmount());
  }

  const { AuthModal } = app.load('AuthModal.tsx');
  let authView;
  await app.renderer.act(async () => {
    authView = app.renderer.create(
      app.React.createElement(AuthModal, { open: true, onCancel: () => {}, onSuccess: () => {} }),
    );
  });
  try {
    const loginForm = authView.root.findByType('Form');
    assert.equal(loginForm.props.initialValues.account, '');
    assert.equal(loginForm.props.initialValues.password, '');
  } finally {
    app.renderer.act(() => authView.unmount());
  }
});
