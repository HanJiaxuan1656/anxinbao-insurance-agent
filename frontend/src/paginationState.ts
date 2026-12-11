import type { PageResult, PaginationParams } from './types';

export const DEFAULT_PAGE = 1;
export const DEFAULT_PAGE_SIZE = 20;
export const PAGE_SIZE_OPTIONS = [10, 20, 50, 100];

/** 产品展示页每页条数：与 3 列网格对齐（6=2 行、12=4 行、18=6 行、24=8 行）。 */
export const PRODUCT_PAGE_SIZE = 6;
export const PRODUCT_PAGE_SIZE_OPTIONS = [6, 12, 18, 24];

export function normalizePagination(
  page: number | string | null | undefined,
  pageSize: number | string | null | undefined,
): PaginationParams {
  const parsedPage = Number(page);
  const parsedSize = Number(pageSize);
  return {
    page: Number.isInteger(parsedPage) && parsedPage >= 1 ? parsedPage : DEFAULT_PAGE,
    page_size:
      Number.isInteger(parsedSize) && parsedSize >= 1 && parsedSize <= 100
        ? parsedSize
        : DEFAULT_PAGE_SIZE,
  };
}

export function totalPagesOf(result: PageResult<unknown>): number {
  if (result.page_size <= 0) return 0;
  return Math.ceil(result.total / result.page_size);
}

export function clampPage(page: number, total: number, pageSize: number): number {
  const maxPage = pageSize > 0 ? Math.max(1, Math.ceil(total / pageSize)) : 1;
  return Math.min(Math.max(1, page), maxPage);
}

export function emptyPage<T>(pagination: PaginationParams): PageResult<T> {
  return { items: [], page: pagination.page, page_size: pagination.page_size, total: 0 };
}

export function pageSlice<T>(items: T[], pagination: PaginationParams): PageResult<T> {
  const start = (pagination.page - 1) * pagination.page_size;
  return {
    items: items.slice(start, start + pagination.page_size),
    page: pagination.page,
    page_size: pagination.page_size,
    total: items.length,
  };
}
