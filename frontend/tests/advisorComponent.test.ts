import assert from 'node:assert/strict';
import test from 'node:test';
import { componentHarness, deferred, jsonResponse } from './componentHarness.ts';

const oldThread = { id: 'old-thread', title: '原有咨询', created_at: '2026-12-17T01:00:00Z', updated_at: '2026-12-17T01:00:00Z' };
const otherThread = { ...oldThread, id: 'other-thread', title: '另一咨询' };
const newThread = { ...oldThread, id: 'new-thread', title: '新建咨询' };

async function mountAdvisor(initialThreads = [oldThread, otherThread]) {
  const creations = [];
  const sent = [];
  const harness = componentHarness({
    fetch: async (url, init = {}) => {
      if (url.startsWith('/api/v1/chat-threads/page')) {
        return jsonResponse({ items: initialThreads, total: initialThreads.length, page: 1, page_size: 20 });
      }
      if (url === '/api/v1/chat-threads' && init.method === 'POST') {
        const pending = deferred();
        creations.push({ ...pending, signal: init.signal });
        return pending.promise;
      }
      if (url.endsWith('/messages')) return jsonResponse({ messages: [], interrupt: null });
      if (url === '/api/v1/chat') {
        sent.push(JSON.parse(init.body));
        return new Response('event: message\ndata: "已接收"\n\nevent: done\ndata: "[DONE]"\n\n');
      }
      throw new Error('Unexpected request: ' + url);
    },
  });
  const { AdvisorPage } = harness.load('AdvisorPage.tsx');
  let view;
  await harness.renderer.act(async () => {
    view = harness.renderer.create(harness.React.createElement(AdvisorPage, {
      initialInput: '', onPrefillConsumed() {}, session: { accessToken: 'synthetic', user: { id: 1, username: 'test', email: 'test@example.test' } },
      onBack() {}, onGoProfile() {}, onSessionExpired() {}, onApplyProduct() {},
    }));
  });
  const text = (node) => node.children.map((child) => typeof child === 'string' ? child : text(child)).join('');
  const button = (label) => view.root.findAllByType('Button').find((node) => text(node) === label);
  const clickNew = () => harness.renderer.act(async () => { button('新建咨询').props.onClick(); });
  const chooseThread = (label) => harness.renderer.act(async () => {
    view.root.findAllByType('button').find((node) => text(node).includes(label)).props.onClick();
  });
  const enter = async (message) => {
    await harness.renderer.act(async () => {
      view.root.findAllByType('Input.TextArea')[0].props.onChange({ target: { value: message } });
    });
    await harness.renderer.act(async () => {
      view.root.findAllByType('Input.TextArea')[0].props.onPressEnter({ shiftKey: false, preventDefault() {} });
    });
  };
  const activeId = () => view.root.findAllByProps({ className: 'thread-item is-active' })
    .map((node) => text(node))[0] ?? '';
  const complete = (index, thread) => harness.renderer.act(async () => { creations[index].resolve(jsonResponse(thread)); });
  return { ...harness, view, creations, sent, button, clickNew, chooseThread, enter, activeId, complete };
}

test('新建咨询等待期间 Enter 不能向旧会话发送，完成后保留输入并发往新会话', async () => {
  const app = await mountAdvisor();
  try {
    await app.clickNew();
    await app.enter('新的问题');
    assert.equal(app.sent.length, 0);
    assert.equal(app.button('发送').props.disabled, true);
    await app.complete(0, newThread);
    await app.enter('新的问题');
    assert.equal(app.sent.length, 1);
    assert.equal(app.sent[0].thread_id, 'new-thread');
  } finally { app.renderer.act(() => app.view.unmount()); }
});

test('连续新建只接受最后一次响应，旧请求晚到不能切换活动会话', async () => {
  const app = await mountAdvisor();
  try {
    await app.clickNew();
    await app.clickNew();
    await app.complete(1, newThread);
    await app.complete(0, { ...newThread, id: 'stale-thread', title: '旧请求咨询' });
    assert.match(app.activeId(), /新建咨询/);
    assert.equal(app.creations[0].signal?.aborted, true);
    await app.enter('选择最后新建');
    assert.equal(app.sent[0].thread_id, 'new-thread');
  } finally { app.renderer.act(() => app.view.unmount()); }
});

test('新建期间选择已有咨询后，迟到创建响应不会覆盖手工选择', async () => {
  const app = await mountAdvisor();
  try {
    await app.clickNew();
    await app.chooseThread('另一咨询');
    await app.complete(0, newThread);
    assert.match(app.activeId(), /另一咨询/);
    assert.equal(app.creations[0].signal?.aborted, true);
    await app.enter('留在已有咨询');
    assert.equal(app.sent[0].thread_id, 'other-thread');
  } finally { app.renderer.act(() => app.view.unmount()); }
});

test('离开顾问页时取消新建请求，卸载后的响应不再触发后续请求', async () => {
  const app = await mountAdvisor();
  await app.clickNew();
  app.renderer.act(() => app.view.unmount());
  assert.equal(app.creations[0].signal?.aborted, true);
  await app.complete(0, newThread);
  assert.equal(app.sent.length, 0);
});

test('首次加载没有会话时的自动创建也能被手工新建操作取代', async () => {
  const app = await mountAdvisor([]);
  try {
    await app.clickNew();
    await app.complete(1, newThread);
    await app.complete(0, { ...newThread, id: 'initial-thread', title: '自动创建咨询' });
    assert.match(app.activeId(), /新建咨询/);
    await app.enter('新操作优先');
    assert.equal(app.sent[0].thread_id, 'new-thread');
  } finally { app.renderer.act(() => app.view.unmount()); }
});
