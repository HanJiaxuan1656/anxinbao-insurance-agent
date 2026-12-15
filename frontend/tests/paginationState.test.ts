import assert from 'node:assert/strict';
import test from 'node:test';

import {
  DEFAULT_PAGE,
  DEFAULT_PAGE_SIZE,
  PRODUCT_PAGE_SIZE,
  PRODUCT_PAGE_SIZE_OPTIONS,
  clampPage,
  emptyPage,
  normalizePagination,
  pageSlice,
  totalPagesOf,
} from '../src/paginationState.ts';

test('normalizePagination 校验页码与每页条数，非法值回退默认', () => {
  assert.deepEqual(normalizePagination('2', '50'), { page: 2, page_size: 50 });
  assert.deepEqual(normalizePagination(0, 1000), {
    page: DEFAULT_PAGE,
    page_size: DEFAULT_PAGE_SIZE,
  });
  assert.deepEqual(normalizePagination('abc', 'abc'), {
    page: DEFAULT_PAGE,
    page_size: DEFAULT_PAGE_SIZE,
  });
  assert.deepEqual(normalizePagination(null, undefined), {
    page: DEFAULT_PAGE,
    page_size: DEFAULT_PAGE_SIZE,
  });
});

test('totalPagesOf 按每页条数向上取整，空数据返回 0', () => {
  assert.equal(totalPagesOf({ items: [], page: 1, page_size: 20, total: 0 }), 0);
  assert.equal(totalPagesOf({ items: [1], page: 1, page_size: 20, total: 1 }), 1);
  assert.equal(totalPagesOf({ items: [], page: 1, page_size: 20, total: 21 }), 2);
  assert.equal(totalPagesOf({ items: [], page: 1, page_size: 0, total: 5 }), 0);
});

test('单页与空数据下页码仍收敛到 1，保证分页器始终可渲染', () => {
  // 分页器不按总数隐藏，因此即使 total < page_size 或 total = 0，也要有有效页码。
  assert.equal(totalPagesOf({ items: [], page: 1, page_size: 20, total: 12 }), 1);
  assert.equal(totalPagesOf({ items: [], page: 1, page_size: 20, total: 0 }), 0);
  assert.equal(clampPage(1, 12, 20), 1);
  assert.equal(clampPage(3, 12, 20), 1);
  assert.equal(clampPage(1, 0, 20), 1);
});

test('clampPage 将页码限制在有效范围内', () => {
  assert.equal(clampPage(3, 50, 20), 3);
  assert.equal(clampPage(99, 50, 20), 3);
  assert.equal(clampPage(0, 50, 20), 1);
  assert.equal(clampPage(5, 0, 20), 1);
});

test('产品展示页每页条数默认 6，可选项与 3 列网格对齐', () => {
  assert.equal(PRODUCT_PAGE_SIZE, 6);
  assert.deepEqual(PRODUCT_PAGE_SIZE_OPTIONS, [6, 12, 18, 24]);
  assert.ok(PRODUCT_PAGE_SIZE_OPTIONS.every((size) => size % 3 === 0));
  // 12 款演示产品：每页 6 条时 2 页，每页 24 条时 1 页但分页器仍可见。
  assert.equal(totalPagesOf({ items: [], page: 1, page_size: PRODUCT_PAGE_SIZE, total: 12 }), 2);
  assert.equal(totalPagesOf({ items: [], page: 1, page_size: 24, total: 12 }), 1);
  assert.equal(clampPage(3, 12, PRODUCT_PAGE_SIZE), 2);
});

test('pageSlice 与 emptyPage 产出统一分页结构', () => {
  const pagination = { page: 2, page_size: 2 };
  const sliced = pageSlice(['a', 'b', 'c', 'd', 'e'], pagination);
  assert.deepEqual(sliced, { items: ['c', 'd'], page: 2, page_size: 2, total: 5 });

  const empty = emptyPage<string>(pagination);
  assert.deepEqual(empty, { items: [], page: 2, page_size: 2, total: 0 });
});

test('末页删除后补查有效页，空列表回到第一页，已取消的请求不重发', async () => {
  const { loadValidPage } = await import('../src/paginationState.ts');
  const requested: number[] = [];
  const controller = new AbortController();
  const load = async (page: number) => {
    requested.push(page);
    return { items: page === 1 ? ['第一条'] : [], page, page_size: 20, total: 20 };
  };
  assert.equal((await loadValidPage(2, load, controller.signal)).page, 1);
  assert.deepEqual(requested, [2, 1]);
  assert.equal((await loadValidPage(3, async (page) => ({ items: [], page, page_size: 20, total: 0 }), controller.signal)).page, 1);
  await assert.rejects(loadValidPage(2, async (page) => { controller.abort(); return load(page); }, controller.signal), { name: 'AbortError' });
  assert.deepEqual(requested, [2, 1, 2]);
});
