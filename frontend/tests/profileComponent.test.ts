import assert from 'node:assert/strict';
import test from 'node:test';
import { componentHarness, jsonResponse } from './componentHarness.ts';

function collectText(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectText).join('');
  if (node && typeof node === 'object' && 'children' in node) {
    return collectText((node as { children: unknown }).children);
  }
  return '';
}

test('ProfilePage 首次挂载仅请求 summary 与当前激活页签，且统计卡片显示全量汇总而非单页估算', async () => {
  const requestedUrls: string[] = [];
  const harness = componentHarness({
    window: {
      location: { search: '', pathname: '/profile' },
      history: { replaceState() {} },
    },
    fetch: async (url: string) => {
      requestedUrls.push(url);
      if (url === '/api/v1/profile/summary') {
        return jsonResponse({
          policies_total: 25,
          active_policies_count: 17,
          orders_total: 8,
          plans_total: 3,
          claims_total: 2,
          tickets_total: 14,
          open_tickets_count: 9,
        });
      }
      if (url.startsWith('/api/v1/policies/page')) {
        return jsonResponse({
          items: [
            {
              id: 'pol-1',
              policy_number: 'POL-2026-001',
              application_no: null,
              order_id: 'ord-1',
              product_id: 1,
              product_name: '安心重疾保',
              insurer: '安心保险',
              category: 'critical_illness',
              insured_name: '张三',
              insured_id_no_masked: '1101**********0011',
              premium_amount: 3200,
              status: 'expired',
              effective_at: '2025-01-01T00:00:00Z',
              expires_at: '2026-01-01T00:00:00Z',
              coverage_snapshot: null,
              created_at: '2025-01-01T00:00:00Z',
            },
          ],
          total: 25,
          page: 1,
          page_size: 20,
        });
      }
      if (url.startsWith('/api/v1/claims/page')) {
        return jsonResponse({ items: [], total: 2, page: 1, page_size: 20 });
      }
      if (url === '/api/v1/policies') {
        return jsonResponse([
          {
            id: 'pol-active',
            policy_number: 'POL-2026-099',
            application_no: null,
            order_id: 'ord-99',
            product_id: 1,
            product_name: '安心重疾保',
            insurer: '安心保险',
            category: 'critical_illness',
            insured_name: '张三',
            insured_id_no_masked: '1101**********0011',
            premium_amount: 3200,
            status: 'active',
            effective_at: '2026-01-01T00:00:00Z',
            expires_at: null,
            coverage_snapshot: null,
            created_at: '2026-01-01T00:00:00Z',
          },
        ]);
      }
      throw new Error('Unexpected request: ' + url);
    },
  });

  const { ProfilePage } = harness.load('ProfilePage.tsx');
  let view: ReturnType<typeof harness.renderer.create>;
  await harness.renderer.act(async () => {
    view = harness.renderer.create(
      harness.React.createElement(ProfilePage, {
        session: {
          accessToken: 'token-1',
          user: { id: 1, username: 'alice', email: 'alice@example.test', displayName: 'Alice', role: 'user' },
        },
        onBackHome() {},
        onGoAdvisor() {},
        onSessionExpired() {},
        onApplyProduct() {},
      }),
    );
  });

  try {
    // 初始加载只调用 summary 与默认 policies 页签，不并发发 6 个请求
    assert.deepEqual(requestedUrls, [
      '/api/v1/profile/summary',
      '/api/v1/policies/page?page=1&page_size=20',
    ]);

    const statButtons = view!.root.findAllByType('button');
    const policiesStat = statButtons.find((node) => collectText(node).includes('我的保单'));
    const ticketsStat = statButtons.find((node) => collectText(node).includes('人工工单'));
    assert.ok(policiesStat && ticketsStat);
    assert.match(collectText(policiesStat), /保障中 17 份/);
    assert.match(collectText(ticketsStat), /跟进中 9 件/);

    // 切换到理赔记录页签，触发懒加载 claims/page
    const claimsStat = statButtons.find((node) => collectText(node).includes('理赔记录'))!;
    await harness.renderer.act(async () => {
      claimsStat.props.onClick();
    });
    assert.equal(requestedUrls.includes('/api/v1/claims/page?page=1&page_size=20'), true);
    assert.equal(requestedUrls.includes('/api/v1/orders/page?page=1&page_size=20'), false);
    assert.equal(requestedUrls.includes('/api/v1/insurance-plans/page?page=1&page_size=20'), false);

    // 申请理赔（演示）时按需加载可选保单清单
    const claimButton = view!.root
      .findAllByType('Button')
      .find((node) => collectText(node).includes('申请理赔（演示）'));
    assert.ok(claimButton);
    await harness.renderer.act(async () => {
      claimButton.props.onClick();
    });
    assert.equal(requestedUrls.includes('/api/v1/policies'), false);
    assert.equal(requestedUrls.filter((url) => url === '/api/v1/policies/page?page=1&page_size=20').length, 2);
    assert.ok(view!.root.findAllByType('Button').some((node) => collectText(node).includes('加载更多保单')));
  } finally {
    harness.renderer.act(() => view!.unmount());
  }
});

test('ProfilePage 配合路由回调切换页签时触发 onTabUrlChange 而不直接修改 window.history', async () => {
  let replaceStateCalled = false;
  const tabUrlChanges: string[] = [];
  const harness = componentHarness({
    window: {
      location: { search: '', pathname: '/profile' },
      history: {
        replaceState() {
          replaceStateCalled = true;
        },
      },
    },
    fetch: async (url: string) => {
      if (url === '/api/v1/profile/summary') {
        return jsonResponse({
          policies_total: 1,
          active_policies_count: 1,
          orders_total: 2,
          plans_total: 0,
          claims_total: 0,
          tickets_total: 0,
          open_tickets_count: 0,
        });
      }
      return jsonResponse({ items: [], total: 0, page: 1, page_size: 20 });
    },
  });

  const { ProfilePage } = harness.load('ProfilePage.tsx');
  let view: ReturnType<typeof harness.renderer.create>;
  await harness.renderer.act(async () => {
    view = harness.renderer.create(
      harness.React.createElement(ProfilePage, {
        initialTab: 'orders',
        onTabUrlChange(nextTab: string) {
          tabUrlChanges.push(nextTab);
        },
        session: {
          accessToken: 'token-1',
          user: { id: 1, username: 'alice', email: 'alice@example.test', displayName: 'Alice', role: 'user' },
        },
        onBackHome() {},
        onGoAdvisor() {},
        onSessionExpired() {},
        onApplyProduct() {},
      }),
    );
  });

  try {
    const claimsStat = view!.root
      .findAllByType('button')
      .find((node) => collectText(node).includes('理赔记录'))!;
    await harness.renderer.act(async () => {
      claimsStat.props.onClick();
    });
    assert.deepEqual(tabUrlChanges, ['claims']);
    assert.equal(replaceStateCalled, false);
  } finally {
    harness.renderer.act(() => view!.unmount());
  }
});
