import { useCallback, useEffect, useRef, useState } from 'react';

import {
  deleteInsurancePlan,
  listHumanTickets,
  listInsurancePlans,
} from '../api';
import { isAbortError, isUnauthorized } from '../components/advisor/advisorFormatters';
import type { HumanTicket, InsurancePlan } from '../types';

export function useAdvisorDrawers(accessToken: string, onSessionExpired: () => void) {
  const [ticketsDrawerOpen, setTicketsDrawerOpen] = useState(false);
  const [tickets, setTickets] = useState<HumanTicket[]>([]);
  const [loadingTickets, setLoadingTickets] = useState(false);
  const [ticketsError, setTicketsError] = useState<string | null>(null);

  const [plansDrawerOpen, setPlansDrawerOpen] = useState(false);
  const [plans, setPlans] = useState<InsurancePlan[]>([]);
  const [loadingPlans, setLoadingPlans] = useState(false);
  const [plansError, setPlansError] = useState<string | null>(null);
  const [deletingPlanId, setDeletingPlanId] = useState<string | null>(null);

  const ticketsAbortRef = useRef<AbortController | null>(null);
  const plansAbortRef = useRef<AbortController | null>(null);

  const abortDrawers = useCallback(() => {
    ticketsAbortRef.current?.abort();
    ticketsAbortRef.current = null;
    plansAbortRef.current?.abort();
    plansAbortRef.current = null;
  }, []);

  const loadInsurancePlans = useCallback(async (): Promise<boolean> => {
    plansAbortRef.current?.abort();
    const controller = new AbortController();
    plansAbortRef.current = controller;
    setLoadingPlans(true);
    setPlansError(null);
    try {
      const loaded = await listInsurancePlans(accessToken, controller.signal);
      if (!controller.signal.aborted) {
        setPlans(loaded);
        return true;
      }
      return false;
    } catch (reason) {
      if (isAbortError(reason) || controller.signal.aborted) return false;
      if (isUnauthorized(reason)) {
        onSessionExpired();
        return false;
      }
      setPlansError(reason instanceof Error ? reason.message : '保险方案加载失败');
      return false;
    } finally {
      if (plansAbortRef.current === controller) {
        plansAbortRef.current = null;
        setLoadingPlans(false);
      } else if (plansAbortRef.current === null) {
        setLoadingPlans(false);
      }
    }
  }, [accessToken, onSessionExpired]);

  const openPlansDrawer = useCallback(() => {
    setPlansDrawerOpen(true);
    void loadInsurancePlans();
  }, [loadInsurancePlans]);

  const handleDeletePlan = useCallback(
    async (planId: string) => {
      if (deletingPlanId) return;
      setDeletingPlanId(planId);
      setPlansError(null);
      try {
        await deleteInsurancePlan(accessToken, planId);
        setPlans((current) => current.filter((plan) => plan.id !== planId));
      } catch (reason) {
        if (isUnauthorized(reason)) {
          onSessionExpired();
          return;
        }
        setPlansError(reason instanceof Error ? reason.message : '删除保险方案失败');
        void loadInsurancePlans();
      } finally {
        setDeletingPlanId((current) => (current === planId ? null : current));
      }
    },
    [accessToken, deletingPlanId, loadInsurancePlans, onSessionExpired],
  );

  const loadHumanTickets = useCallback(async () => {
    ticketsAbortRef.current?.abort();
    const controller = new AbortController();
    ticketsAbortRef.current = controller;
    setLoadingTickets(true);
    setTicketsError(null);
    try {
      const loaded = await listHumanTickets(accessToken, controller.signal);
      if (!controller.signal.aborted) {
        setTickets(loaded);
      }
    } catch (reason) {
      if (isAbortError(reason) || controller.signal.aborted) return;
      if (isUnauthorized(reason)) {
        onSessionExpired();
        return;
      }
      setTicketsError(reason instanceof Error ? reason.message : '人工工单加载失败');
    } finally {
      if (ticketsAbortRef.current === controller) {
        ticketsAbortRef.current = null;
        setLoadingTickets(false);
      } else if (ticketsAbortRef.current === null) {
        setLoadingTickets(false);
      }
    }
  }, [accessToken, onSessionExpired]);

  const openTicketsDrawer = useCallback(() => {
    setTicketsDrawerOpen(true);
    void loadHumanTickets();
  }, [loadHumanTickets]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (params.get('drawer') !== 'plans') return;

    setPlansDrawerOpen(true);
    void loadInsurancePlans().then((completed) => {
      if (!completed) return;
      const nextParams = new URLSearchParams(window.location.search);
      if (nextParams.get('drawer') !== 'plans') return;
      nextParams.delete('drawer');
      const query = nextParams.toString();
      window.history.replaceState(
        {},
        '',
        query ? `${window.location.pathname}?${query}` : window.location.pathname,
      );
    });
  }, [loadInsurancePlans]);

  return {
    ticketsDrawerOpen,
    setTicketsDrawerOpen,
    tickets,
    loadingTickets,
    ticketsError,
    openTicketsDrawer,
    loadHumanTickets,
    plansDrawerOpen,
    setPlansDrawerOpen,
    plans,
    loadingPlans,
    plansError,
    deletingPlanId,
    openPlansDrawer,
    loadInsurancePlans,
    handleDeletePlan,
    abortDrawers,
  };
}
