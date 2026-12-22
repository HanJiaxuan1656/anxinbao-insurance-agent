import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
  type AgentAuthCredential,
  clearAgentKey,
  DEFAULT_PAGE_SIZE,
  listAgentClaimsPage,
  listAgentTicketsPage,
  readAgentKey,
  saveAgentKey,
} from '../api';
import type { AuthSession } from '../types';
import { useAgentClaimsPanel } from './useAgentClaimsPanel';
import { useAgentTicketsPanel } from './useAgentTicketsPanel';
import {
  gateErrorMessage,
  isStaffRole,
  type ClaimStatusFilter,
  type TicketStatusFilter,
  type WorkbenchAuthMode,
  type WorkbenchTab,
} from './workbenchShared';

export type {
  ClaimStatusFilter,
  TicketStatusFilter,
  WorkbenchAuthMode,
  WorkbenchTab,
};

export function useAgentWorkbench(options: {
  initialTab: WorkbenchTab;
  session?: AuthSession | null;
  onTabNavigate?: (nextTab: WorkbenchTab) => void;
  onSessionExpired?: () => void;
}) {
  const { initialTab, session = null, onTabNavigate, onSessionExpired } = options;

  const [activeTab, setActiveTab] = useState<WorkbenchTab>(initialTab);
  const [keyInput, setKeyInput] = useState('');
  const [agentKey, setAgentKey] = useState(() => readAgentKey());
  const [gateError, setGateError] = useState<string | null>(null);

  const rbacToken =
    session?.accessToken && isStaffRole(session.user.role) ? session.accessToken : '';
  const authMode: WorkbenchAuthMode = agentKey ? 'key' : rbacToken ? 'rbac' : 'none';
  const activeAuth = useMemo<AgentAuthCredential | null>(
    () => (agentKey ? agentKey : rbacToken ? { accessToken: rbacToken } : null),
    [agentKey, rbacToken],
  );
  const authModeRef = useRef(authMode);
  authModeRef.current = authMode;
  const roleNotice =
    session && !isStaffRole(session.user.role) && !agentKey
      ? `当前已登录账号「${session.user.displayName || session.user.username}」为普通用户（${session.user.role || 'user'}），可切换客服/管理员账号或输入共享密钥访问。`
      : null;

  const initialTabRef = useRef(initialTab);
  const prevInitialTabRef = useRef(initialTab);
  const authSignature = agentKey ? `key:${agentKey}` : rbacToken ? `rbac:${rbacToken}` : '';
  const loadedAuthRef = useRef('');

  const resetToGateRef = useRef<(message: string | null) => void>(() => undefined);
  const handleGateReset = useCallback((message: string) => {
    resetToGateRef.current(message);
  }, []);
  const handleClearGateError = useCallback(() => {
    setGateError(null);
  }, []);

  const ticketPanel = useAgentTicketsPanel({
    activeAuth,
    authModeRef,
    onGateReset: handleGateReset,
    onSessionExpired,
    onClearGateError: handleClearGateError,
  });
  const claimPanel = useAgentClaimsPanel({
    activeAuth,
    authModeRef,
    onGateReset: handleGateReset,
    onSessionExpired,
    onClearGateError: handleClearGateError,
  });

  const { resetTicketsState, abortTicketsOnUnmount, refreshTickets } = ticketPanel;
  const { resetClaimsState, abortClaimsOnUnmount, refreshClaims } = claimPanel;

  const resetToGate = useCallback(
    (message: string | null) => {
      clearAgentKey();
      resetTicketsState();
      resetClaimsState();
      setAgentKey('');
      setGateError(message);
    },
    [resetClaimsState, resetTicketsState],
  );
  resetToGateRef.current = resetToGate;

  useEffect(() => {
    if (!authSignature || !activeAuth) {
      loadedAuthRef.current = '';
      return;
    }
    if (loadedAuthRef.current === authSignature) return;
    loadedAuthRef.current = authSignature;
    if (initialTabRef.current === 'claims') {
      void refreshClaims(activeAuth);
    } else {
      void refreshTickets(activeAuth);
    }
  }, [activeAuth, authSignature, refreshClaims, refreshTickets]);

  useEffect(() => {
    return () => {
      abortTicketsOnUnmount();
      abortClaimsOnUnmount();
    };
  }, [abortClaimsOnUnmount, abortTicketsOnUnmount]);

  useEffect(() => {
    if (prevInitialTabRef.current === initialTab) return;
    prevInitialTabRef.current = initialTab;
    setActiveTab(initialTab);
    if (!activeAuth) return;
    if (initialTab === 'claims' && !claimPanel.claimsLoaded && !claimPanel.loadingClaims) {
      void refreshClaims(activeAuth, claimPanel.claimPage, claimPanel.claimStatusFilter);
    } else if (
      initialTab === 'tickets' &&
      !ticketPanel.ticketsLoaded &&
      !ticketPanel.loadingTickets
    ) {
      void refreshTickets(activeAuth, ticketPanel.ticketPage, ticketPanel.ticketStatusFilter);
    }
  }, [
    activeAuth,
    claimPanel.claimPage,
    claimPanel.claimStatusFilter,
    claimPanel.claimsLoaded,
    claimPanel.loadingClaims,
    initialTab,
    refreshClaims,
    refreshTickets,
    ticketPanel.loadingTickets,
    ticketPanel.ticketPage,
    ticketPanel.ticketStatusFilter,
    ticketPanel.ticketsLoaded,
  ]);

  function handleTabChange(nextTab: WorkbenchTab) {
    setActiveTab(nextTab);
    onTabNavigate?.(nextTab);
    if (!activeAuth) return;
    if (nextTab === 'claims' && !claimPanel.claimsLoaded && !claimPanel.loadingClaims) {
      void refreshClaims(activeAuth, claimPanel.claimPage, claimPanel.claimStatusFilter);
    } else if (nextTab === 'tickets' && !ticketPanel.ticketsLoaded && !ticketPanel.loadingTickets) {
      void refreshTickets(activeAuth, ticketPanel.ticketPage, ticketPanel.ticketStatusFilter);
    }
  }

  async function enterWorkbench() {
    const trimmed = keyInput.trim();
    if (!trimmed) {
      setGateError('请输入客服密钥');
      return;
    }
    ticketPanel.ticketAbortRef.current?.abort();
    claimPanel.claimAbortRef.current?.abort();
    const controller = new AbortController();
    const targetTab = activeTab;
    if (targetTab === 'claims') {
      claimPanel.claimAbortRef.current = controller;
      claimPanel.setLoadingClaims(true);
      claimPanel.setClaimsError(null);
    } else {
      ticketPanel.ticketAbortRef.current = controller;
      ticketPanel.setLoadingTickets(true);
      ticketPanel.setTicketsError(null);
    }
    setGateError(null);
    try {
      if (targetTab === 'claims') {
        const result = await listAgentClaimsPage(
          trimmed,
          { page: 1, page_size: DEFAULT_PAGE_SIZE },
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        saveAgentKey(trimmed);
        setAgentKey(trimmed);
        claimPanel.setClaims(result.items);
        claimPanel.setClaimTotal(result.total);
        claimPanel.setClaimPage(1);
        claimPanel.setClaimsLoaded(true);
      } else {
        const result = await listAgentTicketsPage(
          trimmed,
          { page: 1, page_size: DEFAULT_PAGE_SIZE },
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        saveAgentKey(trimmed);
        setAgentKey(trimmed);
        ticketPanel.setTickets(result.items);
        ticketPanel.setTicketTotal(result.total);
        ticketPanel.setTicketPage(1);
        ticketPanel.setTicketsLoaded(true);
      }
      setKeyInput(trimmed);
    } catch (reason) {
      if (
        (reason instanceof DOMException && reason.name === 'AbortError') ||
        controller.signal.aborted
      ) {
        return;
      }
      const { text } = gateErrorMessage(reason, '验证客服密钥失败', 'key');
      setGateError(text);
    } finally {
      if (targetTab === 'claims' && claimPanel.claimAbortRef.current === controller) {
        claimPanel.claimAbortRef.current = null;
        claimPanel.setLoadingClaims(false);
      }
      if (targetTab === 'tickets' && ticketPanel.ticketAbortRef.current === controller) {
        ticketPanel.ticketAbortRef.current = null;
        ticketPanel.setLoadingTickets(false);
      }
    }
  }

  function leaveWorkbench() {
    resetToGate(null);
  }

  return {
    activeTab,
    keyInput,
    setKeyInput,
    agentKey,
    authMode,
    activeAuth,
    roleNotice,
    gateError,
    tickets: ticketPanel.tickets,
    ticketPage: ticketPanel.ticketPage,
    ticketTotal: ticketPanel.ticketTotal,
    loadingTickets: ticketPanel.loadingTickets,
    ticketsError: ticketPanel.ticketsError,
    ticketStatusFilter: ticketPanel.ticketStatusFilter,
    setTicketStatusFilter: ticketPanel.setTicketStatusFilter,
    setTicketPage: ticketPanel.setTicketPage,
    selectedTicket: ticketPanel.selectedTicket,
    ticketFormStatus: ticketPanel.ticketFormStatus,
    setTicketFormStatus: ticketPanel.setTicketFormStatus,
    ticketFormNote: ticketPanel.ticketFormNote,
    setTicketFormNote: ticketPanel.setTicketFormNote,
    ticketFormError: ticketPanel.ticketFormError,
    submittingTicket: ticketPanel.submittingTicket,
    ticketAuditLogs: ticketPanel.ticketAuditLogs,
    claims: claimPanel.claims,
    claimPage: claimPanel.claimPage,
    claimTotal: claimPanel.claimTotal,
    loadingClaims: claimPanel.loadingClaims,
    claimsError: claimPanel.claimsError,
    claimStatusFilter: claimPanel.claimStatusFilter,
    setClaimStatusFilter: claimPanel.setClaimStatusFilter,
    setClaimPage: claimPanel.setClaimPage,
    selectedClaim: claimPanel.selectedClaim,
    claimFormStatus: claimPanel.claimFormStatus,
    setClaimFormStatus: claimPanel.setClaimFormStatus,
    claimFormAmount: claimPanel.claimFormAmount,
    setClaimFormAmount: claimPanel.setClaimFormAmount,
    claimFormNote: claimPanel.claimFormNote,
    setClaimFormNote: claimPanel.setClaimFormNote,
    claimFormError: claimPanel.claimFormError,
    setClaimFormError: claimPanel.setClaimFormError,
    submittingClaim: claimPanel.submittingClaim,
    claimAuditLogs: claimPanel.claimAuditLogs,
    handleTabChange,
    enterWorkbench,
    leaveWorkbench,
    refreshTickets,
    refreshClaims,
    openTicketDetail: ticketPanel.openTicketDetail,
    closeTicketDetail: ticketPanel.closeTicketDetail,
    openClaimDetail: claimPanel.openClaimDetail,
    closeClaimDetail: claimPanel.closeClaimDetail,
    submitTicketUpdate: ticketPanel.submitTicketUpdate,
    submitClaimUpdate: claimPanel.submitClaimUpdate,
  };
}
