import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { incidentPayload } from '../advisorState';
import {
  ApiError,
  cancelOrder,
  createClaim,
  DEFAULT_PAGE_SIZE,
  deleteInsurancePlan,
  getProfileSummary,
  listClaimsPage,
  listHumanTicketsPage,
  listInsurancePlansPage,
  listOrdersPage,
  getPolicy,
  listPoliciesPage,
  payOrder,
} from '../api';
import { DEFAULT_PAGE, loadValidPage } from '../paginationState';
import { parseProfileTab, validateClaimDraft, type ProfileTab } from '../profileState';
import { makeClientRequestId } from '../requestId';
import type {
  ClaimRecord,
  HumanTicket,
  InsurancePlan,
  OrderRecord,
  PageResult,
  PaginationParams,
  PolicyRecord,
  ProfileAssetsSummary,
} from '../types';

const EMPTY_SUMMARY: ProfileAssetsSummary = {
  policies_total: 0,
  active_policies_count: 0,
  orders_total: 0,
  plans_total: 0,
  claims_total: 0,
  tickets_total: 0,
  open_tickets_count: 0,
};

export function useProfileAssets(accessToken: string, onSessionExpired: () => void) {
  const [activeTab, setActiveTab] = useState<ProfileTab>(() =>
    parseProfileTab(window.location.search),
  );
  const [summary, setSummary] = useState<ProfileAssetsSummary>(EMPTY_SUMMARY);
  const [policies, setPolicies] = useState<PolicyRecord[]>([]);
  const [orders, setOrders] = useState<OrderRecord[]>([]);
  const [plans, setPlans] = useState<InsurancePlan[]>([]);
  const [claims, setClaims] = useState<ClaimRecord[]>([]);
  const [tickets, setTickets] = useState<HumanTicket[]>([]);
  const [policyOptionsSource, setPolicyOptionsSource] = useState<PolicyRecord[]>([]);
  const [page, setPage] = useState<Record<ProfileTab, number>>({
    policies: DEFAULT_PAGE,
    orders: DEFAULT_PAGE,
    plans: DEFAULT_PAGE,
    claims: DEFAULT_PAGE,
    tickets: DEFAULT_PAGE,
  });
  const [totals, setTotals] = useState<Record<ProfileTab, number>>({
    policies: 0,
    orders: 0,
    plans: 0,
    claims: 0,
    tickets: 0,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [deletingPlanId, setDeletingPlanId] = useState<string | null>(null);
  const [orderActionError, setOrderActionError] = useState<string | null>(null);
  const [payingOrderId, setPayingOrderId] = useState<string | null>(null);
  const [cancellingOrderId, setCancellingOrderId] = useState<string | null>(null);
  const [selectedPolicy, setSelectedPolicy] = useState<PolicyRecord | null>(null);
  const [selectedOrder, setSelectedOrder] = useState<OrderRecord | null>(null);
  const [claimModalOpen, setClaimModalOpen] = useState(false);
  const [claimPolicyId, setClaimPolicyId] = useState('');
  const [claimAmount, setClaimAmount] = useState('');
  const [claimDescription, setClaimDescription] = useState('');
  const [incidentTime, setIncidentTime] = useState('');
  const [claimFormError, setClaimFormError] = useState<string | null>(null);
  const claimRequestId = useRef('');
  const [submittingClaim, setSubmittingClaim] = useState(false);

  const abortRef = useRef<AbortController | null>(null);
  const loadedTabsRef = useRef<Set<ProfileTab>>(new Set());
  const optionsAbort = useRef<AbortController | null>(null);
  const [optionsPage, setOptionsPage] = useState(1);
  const [optionsLoading, setOptionsLoading] = useState(false);
  const [optionsError, setOptionsError] = useState(false);
  const [moreOptions, setMoreOptions] = useState(false);
  const activeTabRef = useRef<ProfileTab>(activeTab);
  activeTabRef.current = activeTab;

  const activePolicies = useMemo(
    () => policyOptionsSource.filter((policy) => policy.status.toLowerCase() === 'active'),
    [policyOptionsSource],
  );
  const claimPolicies = useMemo(
    () => [
      ...activePolicies,
      ...policyOptionsSource.filter((policy) => policy.status === 'expired' && policy.expires_at),
    ],
    [activePolicies, policyOptionsSource],
  );

  const handleLoadError = useCallback(
    (reason: unknown, controller: AbortController) => {
      if (reason instanceof DOMException && reason.name === 'AbortError') return;
      if (controller.signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setError(reason instanceof Error ? reason.message : '个人中心数据加载失败');
    },
    [onSessionExpired],
  );

  const applySummary = useCallback((next: ProfileAssetsSummary) => {
    setSummary(next);
    setTotals({
      policies: next.policies_total,
      orders: next.orders_total,
      plans: next.plans_total,
      claims: next.claims_total,
      tickets: next.tickets_total,
    });
  }, []);

  const loadTab = useCallback(
    async (tab: ProfileTab, targetPage: number, controller: AbortController) => {
      const { signal } = controller;
      async function load<T>(
        fetchPage: (token: string, params: PaginationParams, signal: AbortSignal) => Promise<PageResult<T>>,
        setItems: (items: T[]) => void,
      ) {
        const result = await loadValidPage(
          targetPage,
          (nextPage) => fetchPage(accessToken, { page: nextPage, page_size: DEFAULT_PAGE_SIZE }, signal),
          signal,
        );
        if (signal.aborted) return;
        setItems(result.items);
        setPage((current) => ({ ...current, [tab]: result.page }));
        setTotals((current) => ({ ...current, [tab]: result.total }));
        loadedTabsRef.current.add(tab);
      }
      switch (tab) {
        case 'policies':
          await load(listPoliciesPage, setPolicies);
          return;
        case 'orders':
          await load(listOrdersPage, setOrders);
          return;
        case 'plans':
          await load(listInsurancePlansPage, setPlans);
          return;
        case 'claims':
          await load(listClaimsPage, setClaims);
          return;
        case 'tickets':
          await load(listHumanTicketsPage, setTickets);
          return;
      }
    },
    [accessToken],
  );

  const refreshSummary = useCallback(
    async (signal?: AbortSignal) => {
      const nextSummary = await getProfileSummary(accessToken, signal);
      if (!signal?.aborted) {
        applySummary(nextSummary);
      }
    },
    [accessToken, applySummary],
  );

  const loadSummaryAndTab = useCallback(
    async (tab: ProfileTab, targetPage = DEFAULT_PAGE) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setLoading(true);
      setError(null);
      setPlanError(null);
      try {
        await Promise.all([
          refreshSummary(controller.signal),
          loadTab(tab, targetPage, controller),
        ]);
      } catch (reason) {
        handleLoadError(reason, controller);
      } finally {
        if (abortRef.current === controller) {
          abortRef.current = null;
          setLoading(false);
        }
      }
    },
    [handleLoadError, loadTab, refreshSummary],
  );

  const loadOptions = useCallback(async (pageNumber: number, preferred?: string) => {
    optionsAbort.current?.abort();
    const controller = new AbortController();
    optionsAbort.current = controller;
    setOptionsLoading(true);
    setOptionsError(false);
    setOptionsPage(pageNumber);
    try {
      const result = await listPoliciesPage(accessToken, { page: pageNumber, page_size: 20 }, controller.signal);
      const items = [...result.items];
      if (preferred && !items.some((item) => item.id === preferred)) {
        items.unshift(await getPolicy(accessToken, preferred, controller.signal));
      }
      if (controller.signal.aborted) return;
      setMoreOptions(result.total > pageNumber * result.page_size);
      setPolicyOptionsSource((previous) => {
        const combined = pageNumber === 1 ? items : [...previous, ...items];
        return [...new Map(combined.map((p) => [p.id, p])).values()];
      });
      const eligible = items.find((p) => p.status === 'active') ??
        items.find((p) => p.status === 'expired' && p.expires_at);
      setClaimPolicyId((current) => current || eligible?.id || '');
    } catch (reason) {
      if (controller.signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) onSessionExpired();
      else setOptionsError(true);
    } finally {
      if (!controller.signal.aborted) setOptionsLoading(false);
    }
  }, [accessToken, onSessionExpired]);

  useEffect(() => {
    loadedTabsRef.current.clear();
    void loadSummaryAndTab(activeTabRef.current, DEFAULT_PAGE);
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
      optionsAbort.current?.abort();
    };
  }, [loadSummaryAndTab]);

  useEffect(() => {
    const syncTabFromUrl = () => {
      const next = parseProfileTab(window.location.search);
      setActiveTab(next);
      if (!loadedTabsRef.current.has(next)) {
        void loadSummaryAndTab(next, page[next]);
      }
    };
    window.addEventListener('popstate', syncTabFromUrl);
    return () => window.removeEventListener('popstate', syncTabFromUrl);
  }, [loadSummaryAndTab, page]);

  const changePage = useCallback(
    (tab: ProfileTab, nextPage: number) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setError(null);
      setLoading(true);
      void loadTab(tab, nextPage, controller)
        .catch((reason) => handleLoadError(reason, controller))
        .finally(() => {
          if (abortRef.current === controller) {
            abortRef.current = null;
            setLoading(false);
          }
        });
    },
    [handleLoadError, loadTab],
  );

  const switchTab = useCallback(
    (nextTab: ProfileTab) => {
      setActiveTab(nextTab);
      const params = new URLSearchParams(window.location.search);
      params.set('tab', nextTab);
      window.history.replaceState({}, '', `${window.location.pathname}?${params.toString()}`);
      if (!loadedTabsRef.current.has(nextTab)) {
        changePage(nextTab, page[nextTab]);
      }
    },
    [changePage, page],
  );

  const refreshAll = useCallback(async () => {
    loadedTabsRef.current.clear();
    await loadSummaryAndTab(activeTab, page[activeTab]);
  }, [activeTab, loadSummaryAndTab, page]);

  const handleDeletePlan = useCallback(
    async (planId: string) => {
      if (deletingPlanId) return;
      setDeletingPlanId(planId);
      setPlanError(null);
      try {
        await deleteInsurancePlan(accessToken, planId);
        loadedTabsRef.current.delete('plans');
        await loadSummaryAndTab('plans', page.plans);
      } catch (reason) {
        if (reason instanceof ApiError && reason.status === 401) {
          onSessionExpired();
          return;
        }
        setPlanError(reason instanceof Error ? reason.message : '删除保险方案失败');
        await refreshAll();
      } finally {
        setDeletingPlanId((current) => (current === planId ? null : current));
      }
    },
    [accessToken, deletingPlanId, loadSummaryAndTab, onSessionExpired, page.plans, refreshAll],
  );

  const handlePayPendingOrder = useCallback(
    async (orderId: string) => {
      if (payingOrderId || cancellingOrderId) return;
      setPayingOrderId(orderId);
      setOrderActionError(null);
      try {
        const result = await payOrder(accessToken, orderId);
        setOrders((current) =>
          current.map((item) => (item.id === orderId ? result.order : item)),
        );
        if (selectedOrder?.id === orderId) {
          setSelectedOrder(result.order);
        }
        loadedTabsRef.current.delete('policies');
        loadedTabsRef.current.delete('orders');
        loadedTabsRef.current.delete('plans');
        setActiveTab('policies');
        const params = new URLSearchParams(window.location.search);
        params.set('tab', 'policies');
        window.history.replaceState({}, '', `${window.location.pathname}?${params.toString()}`);
        await loadSummaryAndTab('policies', DEFAULT_PAGE);
      } catch (reason) {
        if (reason instanceof ApiError && reason.status === 401) {
          onSessionExpired();
          return;
        }
        setOrderActionError(reason instanceof Error ? reason.message : '订单支付失败');
      } finally {
        setPayingOrderId((current) => (current === orderId ? null : current));
      }
    },
    [accessToken, cancellingOrderId, loadSummaryAndTab, onSessionExpired, payingOrderId, selectedOrder],
  );

  const handleCancelPendingOrder = useCallback(
    async (orderId: string) => {
      if (payingOrderId || cancellingOrderId) return;
      setCancellingOrderId(orderId);
      setOrderActionError(null);
      try {
        const cancelled = await cancelOrder(accessToken, orderId);
        setOrders((current) =>
          current.map((item) => (item.id === orderId ? cancelled : item)),
        );
        if (selectedOrder?.id === orderId) {
          setSelectedOrder(cancelled);
        }
        const item = cancelled.items[0];
        const snapshot = cancelled.recommendation_snapshot;
        if (item?.plan_id || item?.plan_item_id || snapshot?.plan_id || snapshot?.plan_item_id) {
          loadedTabsRef.current.delete('plans');
          if (activeTab === 'plans') {
            changePage('plans', page.plans);
          }
        }
      } catch (reason) {
        if (reason instanceof ApiError && reason.status === 401) {
          onSessionExpired();
          return;
        }
        setOrderActionError(reason instanceof Error ? reason.message : '取消订单失败');
      } finally {
        setCancellingOrderId((current) => (current === orderId ? null : current));
      }
    },
    [accessToken, activeTab, cancellingOrderId, changePage, onSessionExpired, page.plans, payingOrderId, selectedOrder],
  );

  const openClaimModal = useCallback(
    async (preferredPolicyId?: string) => {
      claimRequestId.current = makeClientRequestId();
      setClaimAmount('');
      setClaimDescription('');
      setIncidentTime('');
      setClaimFormError(null);
      setClaimPolicyId(preferredPolicyId ?? '');
      setPolicyOptionsSource([]);
      setMoreOptions(false);
      setClaimModalOpen(true);
      await loadOptions(1, preferredPolicyId);
    },
    [loadOptions],
  );

  const handleSubmitClaim = useCallback(async () => {
    if (submittingClaim || !claimPolicies.some((p) => p.id === claimPolicyId)) return;
    if (!incidentTime && claimPolicies.find((policy) => policy.id === claimPolicyId)?.status === 'expired') {
      setClaimFormError('补报已到期保单时，请填写保障期内的出险时间');
      return;
    }
    const validated = validateClaimDraft({
      policyId: claimPolicyId,
      amount: claimAmount,
      description: claimDescription,
    });
    if (validated.error) {
      setClaimFormError(validated.error);
      return;
    }

    setSubmittingClaim(true);
    setClaimFormError(null);
    try {
      await createClaim(accessToken, {
        client_request_id: claimRequestId.current,
        policy_id: claimPolicyId,
        incident_at: incidentPayload(incidentTime),
        amount: validated.amount,
        description: validated.description,
      });
      loadedTabsRef.current.delete('claims');
      setClaimModalOpen(false);
      setActiveTab('claims');
      const params = new URLSearchParams(window.location.search);
      params.set('tab', 'claims');
      window.history.replaceState({}, '', `${window.location.pathname}?${params.toString()}`);
      await loadSummaryAndTab('claims', DEFAULT_PAGE);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setClaimFormError(reason instanceof Error ? reason.message : '提交理赔申请失败');
    } finally {
      setSubmittingClaim(false);
    }
  }, [
    accessToken,
    claimAmount,
    claimDescription,
    claimPolicies,
    claimPolicyId,
    incidentTime,
    loadSummaryAndTab,
    onSessionExpired,
    submittingClaim,
  ]);

  return {
    activeTab,
    summary,
    policies,
    orders,
    plans,
    claims,
    tickets,
    claimPolicies,
    policyPicker: {
      loading: optionsLoading,
      failed: optionsError,
      more: moreOptions,
      load: () => loadOptions(optionsError ? optionsPage : optionsPage + 1,
        optionsError && optionsPage === 1 ? claimPolicyId || undefined : undefined),
    },
    page,
    totals,
    loading,
    error,
    planError,
    deletingPlanId,
    orderActionError,
    payingOrderId,
    cancellingOrderId,
    selectedPolicy,
    setSelectedPolicy,
    selectedOrder,
    setSelectedOrder,
    claimModalOpen,
    setClaimModalOpen,
    claimPolicyId,
    setClaimPolicyId,
    claimAmount,
    setClaimAmount,
    claimDescription,
    setClaimDescription,
    incidentTime,
    setIncidentTime,
    claimFormError,
    setClaimFormError,
    submittingClaim,
    switchTab,
    changePage,
    refreshAll,
    handleDeletePlan,
    handlePayPendingOrder,
    handleCancelPendingOrder,
    openClaimModal,
    handleSubmitClaim,
  };
}
