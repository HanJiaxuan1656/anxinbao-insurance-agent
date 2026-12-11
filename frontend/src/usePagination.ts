import { useCallback, useMemo, useState } from 'react';

import { DEFAULT_PAGE, DEFAULT_PAGE_SIZE, clampPage } from './paginationState';
import type { PageResult, PaginationParams } from './types';

export interface PaginationController {
  pagination: PaginationParams;
  total: number;
  setPage: (page: number) => void;
  setPageSize: (size: number) => void;
  reset: () => void;
  applyResult: (result: PageResult<unknown>) => void;
  clampToResult: (result: PageResult<unknown>) => void;
}

/** 管理单个列表的分页状态：页码、每页条数与总数。 */
export function usePagination(initialPageSize = DEFAULT_PAGE_SIZE): PaginationController {
  const [pagination, setPagination] = useState<PaginationParams>({
    page: DEFAULT_PAGE,
    page_size: initialPageSize,
  });
  const [total, setTotal] = useState(0);

  const setPage = useCallback((page: number) => {
    setPagination((current) => ({ ...current, page: Math.max(1, page) }));
  }, []);

  const setPageSize = useCallback((size: number) => {
    setPagination({ page: DEFAULT_PAGE, page_size: Math.max(1, size) });
  }, []);

  const reset = useCallback(() => {
    setPagination({ page: DEFAULT_PAGE, page_size: initialPageSize });
    setTotal(0);
  }, [initialPageSize]);

  const applyResult = useCallback((result: PageResult<unknown>) => {
    setTotal(result.total);
  }, []);

  const clampToResult = useCallback((result: PageResult<unknown>) => {
    setTotal(result.total);
    setPagination((current) => {
      const clamped = clampPage(current.page, result.total, result.page_size);
      return clamped === current.page ? current : { ...current, page: clamped };
    });
  }, []);

  return useMemo(
    () => ({ pagination, total, setPage, setPageSize, reset, applyResult, clampToResult }),
    [pagination, total, setPage, setPageSize, reset, applyResult, clampToResult],
  );
}
