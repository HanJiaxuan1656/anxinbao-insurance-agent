import { useCallback, useEffect, useRef, useState } from 'react';

import {
  getAllowedClaimNextStatuses,
  isAgentClaimStatus,
  validateAgentClaimUpdate,
} from '../agentClaimState';
import {
  isAgentTicketStatus,
  validateAgentTicketUpdate,
} from '../agentTicketState';
import {
  ApiError,
  clearAgentKey,
  DEFAULT_PAGE_SIZE,
  listAgentClaimAuditLogs,
  listAgentClaimsPage,
  listAgentTicketAuditLogs,
  listAgentTicketsPage,
  readAgentKey,
  saveAgentKey,
  updateAgentClaim,
  updateAgentTicket,
} from '../api';
import { loadValidPage } from '../paginationState';
import type {
  AgentAuditLogRecord,
  AgentClaim,
  AgentTicket,
  AgentTicketStatus,
  ClaimStatus,
} from '../types';
import { createEditorScope } from '../workbenchState';

export type WorkbenchTab = 'tickets' | 'claims';
export type TicketStatusFilter = AgentTicketStatus | 'all';
export type ClaimStatusFilter = ClaimStatus | 'all';

function gateErrorMessage(reason: unknown, fallback: string): { isGate: boolean; text: string } {
  if (reason instanceof ApiError && (reason.status === 401 || reason.status === 503)) {
    return {
      isGate: true,
      text:
        reason.status === 401
          ? '密钥无效或已失效，请重新输入'
          : '服务端未配置 AGENT_TICKET_KEY，后台工作台接口已禁用',
    };
  }
  return {
    isGate: false,
    text: reason instanceof ApiError ? reason.message : fallback,
  };
}

export function useAgentWorkbench(options: {
  initialTab: WorkbenchTab;
  onTabNavigate?: (nextTab: WorkbenchTab) => void;
}) {
  const { initialTab, onTabNavigate } = options;

  const [activeTab, setActiveTab] = useState<WorkbenchTab>(initialTab);
  const [keyInput, setKeyInput] = useState('');
  const [agentKey, setAgentKey] = useState(() => readAgentKey());
  const [gateError, setGateError] = useState<string | null>(null);

  // 人工工单状态
  const [tickets, setTickets] = useState<AgentTicket[]>([]);
  const [ticketPage, setTicketPage] = useState(1);
  const [ticketTotal, setTicketTotal] = useState(0);
  const [ticketsLoaded, setTicketsLoaded] = useState(false);
  const [loadingTickets, setLoadingTickets] = useState(false);
  const [ticketsError, setTicketsError] = useState<string | null>(null);
  const [ticketStatusFilter, setTicketStatusFilter] = useState<TicketStatusFilter>('all');
  const [selectedTicket, setSelectedTicket] = useState<AgentTicket | null>(null);
  const [ticketFormStatus, setTicketFormStatus] = useState<AgentTicketStatus>('in_progress');
  const [ticketFormNote, setTicketFormNote] = useState('');
  const [ticketFormError, setTicketFormError] = useState<string | null>(null);
  const [submittingTicket, setSubmittingTicket] = useState(false);
  const [ticketAuditLogs, setTicketAuditLogs] = useState<AgentAuditLogRecord[]>([]);

  // 理赔审核状态
  const [claims, setClaims] = useState<AgentClaim[]>([]);
  const [claimPage, setClaimPage] = useState(1);
  const [claimTotal, setClaimTotal] = useState(0);
  const [claimsLoaded, setClaimsLoaded] = useState(false);
  const [loadingClaims, setLoadingClaims] = useState(false);
  const [claimsError, setClaimsError] = useState<string | null>(null);
  const [claimStatusFilter, setClaimStatusFilter] = useState<ClaimStatusFilter>('all');
  const [selectedClaim, setSelectedClaim] = useState<AgentClaim | null>(null);
  const [claimFormStatus, setClaimFormStatus] = useState<ClaimStatus>('reviewing');
  const [claimFormAmount, setClaimFormAmount] = useState('');
  const [claimFormNote, setClaimFormNote] = useState('');
  const [claimFormError, setClaimFormError] = useState<string | null>(null);
  const [submittingClaim, setSubmittingClaim] = useState(false);
  const [claimAuditLogs, setClaimAuditLogs] = useState<AgentAuditLogRecord[]>([]);

  const [ticketEditor] = useState(createEditorScope);
  const [claimEditor] = useState(createEditorScope);
  const ticketAbortRef = useRef<AbortController | null>(null);
  const claimAbortRef = useRef<AbortController | null>(null);
  const ticketAuditAbortRef = useRef<AbortController | null>(null);
  const claimAuditAbortRef = useRef<AbortController | null>(null);
  const initialKeyRef = useRef(agentKey);
  const initialTabRef = useRef(initialTab);
  const prevInitialTabRef = useRef(initialTab);

  const resetToGate = useCallback((message: string | null) => {
    clearAgentKey();
    ticketEditor.reset();
    claimEditor.reset();
    setSubmittingTicket(false);
    setSubmittingClaim(false);
    ticketAbortRef.current?.abort();
    claimAbortRef.current?.abort();
    ticketAuditAbortRef.current?.abort();
    claimAuditAbortRef.current?.abort();
    ticketAbortRef.current = null;
    claimAbortRef.current = null;
    ticketAuditAbortRef.current = null;
    claimAuditAbortRef.current = null;
    setLoadingTickets(false);
    setLoadingClaims(false);
    setTicketStatusFilter('all');
    setClaimStatusFilter('all');
    setAgentKey('');
    setTickets([]);
    setTicketsLoaded(false);
    setSelectedTicket(null);
    setTicketAuditLogs([]);
    setTicketsError(null);
    setTicketFormError(null);
    setClaims([]);
    setClaimsLoaded(false);
    setSelectedClaim(null);
    setClaimAuditLogs([]);
    setClaimsError(null);
    setClaimFormError(null);
    setGateError(message);
  }, [claimEditor, ticketEditor]);

  const loadTicketAudits = useCallback(async (key: string, ticketId: string) => {
    ticketAuditAbortRef.current?.abort();
    const controller = new AbortController();
    ticketAuditAbortRef.current = controller;
    setTicketAuditLogs([]);
    try {
      const logs = await listAgentTicketAuditLogs(key, ticketId, controller.signal);
      if (!controller.signal.aborted) {
        setTicketAuditLogs(logs);
      }
    } catch {
      // 审计记录为辅助信息，加载失败时不打断工单处理主流程
    } finally {
      if (ticketAuditAbortRef.current === controller) {
        ticketAuditAbortRef.current = null;
      }
    }
  }, []);

  const loadClaimAudits = useCallback(async (key: string, claimId: string) => {
    claimAuditAbortRef.current?.abort();
    const controller = new AbortController();
    claimAuditAbortRef.current = controller;
    setClaimAuditLogs([]);
    try {
      const logs = await listAgentClaimAuditLogs(key, claimId, controller.signal);
      if (!controller.signal.aborted) {
        setClaimAuditLogs(logs);
      }
    } catch {
      // 审计记录为辅助信息，加载失败时不打断理赔审核主流程
    } finally {
      if (claimAuditAbortRef.current === controller) {
        claimAuditAbortRef.current = null;
      }
    }
  }, []);

  const refreshTickets = useCallback(
    async (key: string, targetPage = 1, status: TicketStatusFilter = 'all', afterUpdate = false) => {
      // 同页提交后的补查不能使另一条记录正在进行的提交失效。
      if (!afterUpdate) ticketEditor.changeList();
      const view = ticketEditor.capture();
      ticketAbortRef.current?.abort();
      const controller = new AbortController();
      ticketAbortRef.current = controller;
      setLoadingTickets(true);
      setTicketsError(null);
      setGateError(null);
      try {
        const result = await loadValidPage(targetPage, (page) => listAgentTicketsPage(
          key, { page, page_size: DEFAULT_PAGE_SIZE }, status, controller.signal,
        ), controller.signal);
        if (controller.signal.aborted) return;
        setTickets(result.items);
        setTicketTotal(result.total);
        setTicketPage(result.page);
        setTicketsLoaded(true);
        if (!afterUpdate && view.isCurrent() && !result.items.some((item) => item.id === view.id)) {
          ticketEditor.close();
          setSelectedTicket(null);
          setTicketAuditLogs([]);
        }
      } catch (reason) {
        if (
          (reason instanceof DOMException && reason.name === 'AbortError') ||
          controller.signal.aborted
        ) {
          return;
        }
        const { isGate, text } = gateErrorMessage(reason, '工单列表加载失败');
        if (isGate) {
          resetToGate(text);
        } else {
          setTicketsError(text);
        }
      } finally {
        if (ticketAbortRef.current === controller) {
          ticketAbortRef.current = null;
          setLoadingTickets(false);
        }
      }
    },
    [ticketEditor, resetToGate],
  );

  const refreshClaims = useCallback(
    async (key: string, targetPage = 1, status: ClaimStatusFilter = 'all', afterUpdate = false) => {
      // 同页提交后的补查不能使另一条记录正在进行的提交失效。
      if (!afterUpdate) claimEditor.changeList();
      const view = claimEditor.capture();
      claimAbortRef.current?.abort();
      const controller = new AbortController();
      claimAbortRef.current = controller;
      setLoadingClaims(true);
      setClaimsError(null);
      setGateError(null);
      try {
        const result = await loadValidPage(targetPage, (page) => listAgentClaimsPage(
          key, { page, page_size: DEFAULT_PAGE_SIZE }, status, controller.signal,
        ), controller.signal);
        if (controller.signal.aborted) return;
        setClaims(result.items);
        setClaimTotal(result.total);
        setClaimPage(result.page);
        setClaimsLoaded(true);
        // 列表刷新不能把表单的原版本替换成新版本，否则旧输入会覆盖新审核。
        if (!afterUpdate && view.isCurrent() && !result.items.some((item) => item.id === view.id)) {
          claimEditor.close();
          setSelectedClaim(null);
          setClaimAuditLogs([]);
        }
      } catch (reason) {
        if (
          (reason instanceof DOMException && reason.name === 'AbortError') ||
          controller.signal.aborted
        ) {
          return;
        }
        const { isGate, text } = gateErrorMessage(reason, '理赔列表加载失败');
        if (isGate) {
          resetToGate(text);
        } else {
          setClaimsError(text);
        }
      } finally {
        if (claimAbortRef.current === controller) {
          claimAbortRef.current = null;
          setLoadingClaims(false);
        }
      }
    },
    [claimEditor, resetToGate],
  );

  useEffect(() => {
    const storedKey = initialKeyRef.current;
    if (storedKey) {
      if (initialTabRef.current === 'claims') {
        void refreshClaims(storedKey);
      } else {
        void refreshTickets(storedKey);
      }
    }
    return () => {
      ticketEditor.reset();
      claimEditor.reset();
      ticketAbortRef.current?.abort();
      ticketAbortRef.current = null;
      claimAbortRef.current?.abort();
      claimAbortRef.current = null;
      ticketAuditAbortRef.current?.abort();
      ticketAuditAbortRef.current = null;
      claimAuditAbortRef.current?.abort();
      claimAuditAbortRef.current = null;
    };
  }, [claimEditor, refreshClaims, refreshTickets, ticketEditor]);

  useEffect(() => {
    if (prevInitialTabRef.current === initialTab) return;
    prevInitialTabRef.current = initialTab;
    setActiveTab(initialTab);
    if (!agentKey) return;
    if (initialTab === 'claims' && !claimsLoaded && !loadingClaims) {
      void refreshClaims(agentKey, claimPage, claimStatusFilter);
    } else if (initialTab === 'tickets' && !ticketsLoaded && !loadingTickets) {
      void refreshTickets(agentKey, ticketPage, ticketStatusFilter);
    }
  }, [
    agentKey,
    claimPage,
    claimStatusFilter,
    claimsLoaded,
    initialTab,
    loadingClaims,
    loadingTickets,
    refreshClaims,
    refreshTickets,
    ticketPage,
    ticketStatusFilter,
    ticketsLoaded,
  ]);

  function handleTabChange(nextTab: WorkbenchTab) {
    setActiveTab(nextTab);
    if (onTabNavigate) {
      onTabNavigate(nextTab);
    } else {
      const nextPath = nextTab === 'claims' ? '/agent/claims' : '/agent/tickets';
      if (window.location.pathname !== nextPath) {
        window.history.replaceState({}, '', nextPath);
      }
    }
    if (!agentKey) return;
    if (nextTab === 'claims' && !claimsLoaded && !loadingClaims) {
      void refreshClaims(agentKey, claimPage, claimStatusFilter);
    } else if (nextTab === 'tickets' && !ticketsLoaded && !loadingTickets) {
      void refreshTickets(agentKey, ticketPage, ticketStatusFilter);
    }
  }

  async function enterWorkbench() {
    const trimmed = keyInput.trim();
    if (!trimmed) {
      setGateError('请输入客服密钥');
      return;
    }
    ticketAbortRef.current?.abort();
    claimAbortRef.current?.abort();
    const controller = new AbortController();
    const targetTab = activeTab;
    if (targetTab === 'claims') {
      claimAbortRef.current = controller;
      setLoadingClaims(true);
      setClaimsError(null);
    } else {
      ticketAbortRef.current = controller;
      setLoadingTickets(true);
      setTicketsError(null);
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
        setClaims(result.items);
        setClaimTotal(result.total);
        setClaimPage(1);
        setClaimsLoaded(true);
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
        setTickets(result.items);
        setTicketTotal(result.total);
        setTicketPage(1);
        setTicketsLoaded(true);
      }
      setKeyInput(trimmed);
    } catch (reason) {
      if (
        (reason instanceof DOMException && reason.name === 'AbortError') ||
        controller.signal.aborted
      ) {
        return;
      }
      const { text } = gateErrorMessage(reason, '验证客服密钥失败');
      setGateError(text);
    } finally {
      if (targetTab === 'claims' && claimAbortRef.current === controller) {
        claimAbortRef.current = null;
        setLoadingClaims(false);
      }
      if (targetTab === 'tickets' && ticketAbortRef.current === controller) {
        ticketAbortRef.current = null;
        setLoadingTickets(false);
      }
    }
  }

  function leaveWorkbench() {
    resetToGate(null);
  }

  function closeTicketDetail() {
    ticketAuditAbortRef.current?.abort();
    ticketAuditAbortRef.current = null;
    ticketEditor.close();
    setSelectedTicket(null);
    setTicketAuditLogs([]);
    setSubmittingTicket(false);
  }

  function openTicketDetail(row: AgentTicket) {
    ticketEditor.open(row.id);
    setSubmittingTicket(false);
    setSelectedTicket(row);
    setTicketFormStatus(isAgentTicketStatus(row.status) ? row.status : 'open');
    setTicketFormNote(row.handler_note ?? '');
    setTicketFormError(null);
    if (agentKey) {
      void loadTicketAudits(agentKey, row.id);
    }
  }

  function closeClaimDetail() {
    claimAuditAbortRef.current?.abort();
    claimAuditAbortRef.current = null;
    claimEditor.close();
    setSelectedClaim(null);
    setClaimAuditLogs([]);
    setSubmittingClaim(false);
  }

  function openClaimDetail(row: AgentClaim) {
    claimEditor.open(row.id);
    setSubmittingClaim(false);
    setSelectedClaim(row);
    const allowed = getAllowedClaimNextStatuses(row.status);
    const defaultNext =
      row.status === 'submitted' && allowed.includes('reviewing')
        ? 'reviewing'
        : isAgentClaimStatus(row.status)
          ? row.status
          : 'reviewing';
    setClaimFormStatus(defaultNext);
    setClaimFormAmount(
      row.approved_amount == null ? '' : String(row.approved_amount),
    );
    setClaimFormNote(row.review_note ?? '');
    setClaimFormError(null);
    if (agentKey) {
      void loadClaimAudits(agentKey, row.id);
    }
  }

  async function submitTicketUpdate() {
    if (!selectedTicket || !agentKey || submittingTicket) return;
    const edit = ticketEditor.capture();
    const error = validateAgentTicketUpdate(ticketFormStatus, ticketFormNote);
    if (error) {
      setTicketFormError(error);
      return;
    }
    setSubmittingTicket(true);
    setTicketFormError(null);
    try {
      const updated = await updateAgentTicket(agentKey, selectedTicket.id, {
        status: ticketFormStatus,
        expected_updated_at: selectedTicket.updated_at,
        handler_note: ticketFormNote.trim() || null,
      });
      if (!edit.sameList() || updated.id !== edit.id) return;
      setTickets((current) =>
        current.map((ticket) => (
          ticket.id === updated.id && ticket.updated_at === selectedTicket.updated_at ? updated : ticket
        )),
      );
      if (edit.isCurrent()) {
        setSelectedTicket(updated);
        setTicketFormNote(updated.handler_note ?? '');
        void loadTicketAudits(agentKey, updated.id);
      }
      if (ticketStatusFilter !== 'all' && updated.status !== ticketStatusFilter) {
        if (edit.isCurrent()) closeTicketDetail();
        await refreshTickets(agentKey, ticketPage, ticketStatusFilter, true);
      }
    } catch (reason) {
      if (!edit.isCurrent()) return;
      const { isGate, text } = gateErrorMessage(reason, '状态更新失败');
      if (isGate) {
        resetToGate(text);
      } else if (reason instanceof ApiError && reason.status === 409) {
        closeTicketDetail();
        const reload = refreshTickets(agentKey, ticketPage, ticketStatusFilter);
        const conflict = ticketEditor.capture();
        await reload;
        if (conflict.sameList() && !ticketEditor.capture().id) {
          setTicketsError((errorMsg) => errorMsg ?? '工单已更新，未覆盖其他客服的修改。请重新打开核对。');
        }
      } else {
        setTicketFormError(text);
      }
    } finally {
      if (edit.isCurrent()) setSubmittingTicket(false);
    }
  }

  async function submitClaimUpdate() {
    if (!selectedClaim || !agentKey || submittingClaim) return;
    const edit = claimEditor.capture();
    const validated = validateAgentClaimUpdate({
      currentStatus: selectedClaim.status,
      nextStatus: claimFormStatus,
      amountInput: claimFormStatus === 'approved' ? claimFormAmount : '',
      reviewNote: claimFormNote,
      approvedAmount: selectedClaim.approved_amount,
    });
    if (validated.error) {
      setClaimFormError(validated.error);
      return;
    }
    setSubmittingClaim(true);
    setClaimFormError(null);
    try {
      const updated = await updateAgentClaim(agentKey, selectedClaim.id, {
        status: claimFormStatus,
        expected_updated_at: selectedClaim.updated_at,
        approved_amount: validated.amount,
        review_note: validated.reviewNote,
      });
      if (!edit.sameList() || updated.id !== edit.id) return;
      setClaims((current) =>
        current.map((claim) => (
          claim.id === updated.id && claim.updated_at === selectedClaim.updated_at ? updated : claim
        )),
      );
      if (edit.isCurrent()) {
        setSelectedClaim(updated);
        setClaimFormAmount(updated.approved_amount == null ? '' : String(updated.approved_amount));
        setClaimFormNote(updated.review_note ?? '');
        void loadClaimAudits(agentKey, updated.id);
      }
      if (claimStatusFilter !== 'all' && updated.status !== claimStatusFilter) {
        if (edit.isCurrent()) closeClaimDetail();
        await refreshClaims(agentKey, claimPage, claimStatusFilter, true);
      }
    } catch (reason) {
      if (!edit.isCurrent()) return;
      const { isGate, text } = gateErrorMessage(reason, '理赔审核提交失败');
      if (isGate) {
        resetToGate(text);
      } else if (reason instanceof ApiError && reason.status === 409) {
        closeClaimDetail();
        const reload = refreshClaims(agentKey, claimPage, claimStatusFilter);
        const conflict = claimEditor.capture();
        await reload;
        if (conflict.sameList() && !claimEditor.capture().id) {
          setClaimsError((errorMsg) => errorMsg ?? '该案件状态或审核内容已变化，未提交本次修改。请重新打开案件核对。');
        }
      } else {
        setClaimFormError(text);
      }
    } finally {
      if (edit.isCurrent()) setSubmittingClaim(false);
    }
  }

  return {
    activeTab,
    keyInput,
    setKeyInput,
    agentKey,
    gateError,
    tickets,
    ticketPage,
    ticketTotal,
    loadingTickets,
    ticketsError,
    ticketStatusFilter,
    setTicketStatusFilter,
    setTicketPage,
    selectedTicket,
    ticketFormStatus,
    setTicketFormStatus,
    ticketFormNote,
    setTicketFormNote,
    ticketFormError,
    submittingTicket,
    ticketAuditLogs,
    claims,
    claimPage,
    claimTotal,
    loadingClaims,
    claimsError,
    claimStatusFilter,
    setClaimStatusFilter,
    setClaimPage,
    selectedClaim,
    claimFormStatus,
    setClaimFormStatus,
    claimFormAmount,
    setClaimFormAmount,
    claimFormNote,
    setClaimFormNote,
    claimFormError,
    setClaimFormError,
    submittingClaim,
    claimAuditLogs,
    handleTabChange,
    enterWorkbench,
    leaveWorkbench,
    refreshTickets,
    refreshClaims,
    openTicketDetail,
    closeTicketDetail,
    openClaimDetail,
    closeClaimDetail,
    submitTicketUpdate,
    submitClaimUpdate,
  };
}
