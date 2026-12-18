import assert from 'node:assert/strict';
import test from 'node:test';
import { createRequire } from 'node:module';
import { componentHarness, jsonResponse } from './componentHarness.ts';

const require = createRequire(import.meta.url);
const { MemoryRouter } = require('react-router-dom');

function collectText(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join('');
  if (node && typeof node === 'object' && 'children' in node) {
    return collectText((node as { children: unknown }).children);
  }
  return '';
}

test('App 路由守卫：未登录访问受保护路径重定向首页，未知路径显示 404 页面', async () => {
  const harness = componentHarness({
    fetch: async (url: string) => {
      if (url.startsWith('/api/v1/products/page')) {
        return jsonResponse({ items: [], total: 0, page: 1, page_size: 9 });
      }
      throw new Error('Unexpected fetch in routing test: ' + url);
    },
  });
  const App = harness.load('App.tsx').default;

  // 1. 未登录访问 /advisor -> 重定向到首页 '/'，并在登录框引导回跳
  let view: ReturnType<typeof harness.renderer.create>;
  await harness.renderer.act(async () => {
    view = harness.renderer.create(
      harness.React.createElement(
        MemoryRouter,
        { initialEntries: ['/advisor'] },
        harness.React.createElement(App),
      ),
    );
  });
  try {
    const htmlText = collectText(view!.toJSON());
    assert.match(htmlText, /安心保/);
  } finally {
    harness.renderer.act(() => view!.unmount());
  }

  // 2. 未知路径 -> 渲染 NotFoundPage（404）
  let notFoundView: ReturnType<typeof harness.renderer.create>;
  await harness.renderer.act(async () => {
    notFoundView = harness.renderer.create(
      harness.React.createElement(
        MemoryRouter,
        { initialEntries: ['/no-such-route'] },
        harness.React.createElement(App),
      ),
    );
  });
  try {
    const results = notFoundView!.root.findAllByType('Result');
    assert.equal(results.length, 1);
    assert.equal(results[0].props.status, '404');
    assert.equal(results[0].props.title, '404');
  } finally {
    harness.renderer.act(() => notFoundView!.unmount());
  }
});

test('App 路由：已登录访问 /profile 渲染个人中心', async () => {
  const harness = componentHarness({
    localStorage: {
      'insurance-mall-auth-v3': JSON.stringify({
        accessToken: 'token-1',
        user: {
          id: 7,
          username: 'alice',
          email: 'alice@example.test',
          displayName: 'Alice',
          role: 'user',
        },
      }),
    },
    fetch: async (url: string) => {
      if (url === '/api/v1/auth/me') {
        return jsonResponse({
          id: 7,
          username: 'alice',
          email: 'alice@example.test',
          display_name: 'Alice',
          role: 'user',
        });
      }
      if (url === '/api/v1/profile/summary') {
        return jsonResponse({
          policies_total: 1,
          active_policies_count: 1,
          orders_total: 0,
          plans_total: 0,
          claims_total: 0,
          tickets_total: 0,
          open_tickets_count: 0,
        });
      }
      if (url.startsWith('/api/v1/policies/page')) {
        return jsonResponse({ items: [], total: 1, page: 1, page_size: 10 });
      }
      throw new Error('Unexpected fetch in authenticated route test: ' + url);
    },
  });
  const App = harness.load('App.tsx').default;
  let view: ReturnType<typeof harness.renderer.create>;
  await harness.renderer.act(async () => {
    view = harness.renderer.create(
      harness.React.createElement(
        MemoryRouter,
        { initialEntries: ['/profile'] },
        harness.React.createElement(App),
      ),
    );
    await new Promise((r) => setTimeout(r, 0));
  });
  try {
    const htmlText = collectText(view!.toJSON());
    assert.match(htmlText, /个人资产概览|个人中心/);
  } finally {
    harness.renderer.act(() => view!.unmount());
  }
});

test('App 路由：工作台子路径 /agent/claims 渲染理赔工作台 Tab', async () => {
  const harness = componentHarness({
    fetch: async () => jsonResponse({ items: [], total: 0, page: 1, page_size: 10 }),
  });
  const App = harness.load('App.tsx').default;
  let view: ReturnType<typeof harness.renderer.create>;
  await harness.renderer.act(async () => {
    view = harness.renderer.create(
      harness.React.createElement(
        MemoryRouter,
        { initialEntries: ['/agent/claims'] },
        harness.React.createElement(App),
      ),
    );
    // 给 React.lazy 一次微任务冲刷机会
    await new Promise((r) => setTimeout(r, 0));
  });
  try {
    const htmlText = collectText(view!.toJSON());
    assert.match(htmlText, /客服与理赔工作台/);
  } finally {
    harness.renderer.act(() => view!.unmount());
  }
});
