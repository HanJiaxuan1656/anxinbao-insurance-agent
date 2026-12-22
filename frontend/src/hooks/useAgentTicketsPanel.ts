import { useCallback, useRef, useState } from 'react';

import {
  isAgentTicketStatus,
  validateAgentTicketUpdate,
} from '../agentTicketState';
import {
  type AgentAuthCredential,
  ApiError,
  DEFAULT_PAGE_SIZE,
  listAgentTicketAuditLogs,
  listAgentTicketsPage,
  updateAgentTicket,
} from '../api';
import { loadValidPage } from '../paginationState';
import type {
  AgentAuditLogRecord,
  AgentTicket,
  AgentTicketStatus,
} from '../types';
import { createEditorScope } from '../workbenchState';
import {
  gateErrorMessage,
  type TicketStatusFilter,
  type WorkbenchAuthMode,
} from './workbenchShared';

export function useAgentTicketsPanel(options: {
  activeAuth: AgentAuthCredential | null;
  authModeRef: React.MutableRefObject<WorkbenchAuthMode>;
  onGateReset: (message: string) => void;
  onSessionExpired?: () => void;
  onClearGateError: () => void;
}) {
  const { activeAuth, authModeRef, onGateReset, onSessionExpired, onClearGateError } = options;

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

  const [ticketEditor] = useState(createEditorScope);
  const ticketAbortRef = useRef<AbortController | null>(null);
  const ticketAuditAbortRef = useRef<AbortController | null>(null);

  const resetTicketsState = useCallback(() => {
    ticketEditor.reset();
    setSubmittingTicket(false);
    ticketAbortRef.current?.abort();
    ticketAuditAbortRef.current?.abort();
    ticketAbortRef.current = null;
    ticketAuditAbortRef.current = null;
    setLoadingTickets(false);
    setTicketStatusFilter('all');
    setTickets([]);
    setTicketsLoaded(false);
    setSelectedTicket(null);
    setTicketAuditLogs([]);
    setTicketsError(null);
    setTicketFormError(null);
  }, [ticketEditor]);

  const abortTicketsOnUnmount = useCallback(() => {
    ticketEditor.reset();
    ticketAbortRef.current?.abort();
    ticketAbortRef.current = null;
    ticketAuditAbortRef.current?.abort();
    ticketAuditAbortRef.current = null;
  }, [ticketEditor]);

  const loadTicketAudits = useCallback(async (auth: AgentAuthCredential, ticketId: string) => {
    ticketAuditAbortRef.current?.abort();
    const controller = new AbortController();
    ticketAuditAbortRef.current = controller;
    setTicketAuditLogs([]);
    try {
      const logs = await listAgentTicketAuditLogs(auth, ticketId, controller.signal);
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

  const refreshTickets = useCallback(
    async (
      auth: AgentAuthCredential,
      targetPage = 1,
      status: TicketStatusFilter = 'all',
      afterUpdate = false,
    ) => {
      if (!afterUpdate) ticketEditor.changeList();
      const view = ticketEditor.capture();
      ticketAbortRef.current?.abort();
      const controller = new AbortController();
      ticketAbortRef.current = controller;
      setLoadingTickets(true);
      setTicketsError(null);
      onClearGateError();
      try {
        const result = await loadValidPage(
          targetPage,
          (page) =>
            listAgentTicketsPage(
              auth,
              { page, page_size: DEFAULT_PAGE_SIZE },
              status,
              controller.signal,
            ),
          controller.signal,
        );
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
        const { isGate, expiredSession, text } = gateErrorMessage(
          reason,
          '工单列表加载失败',
          authModeRef.current,
        );
        if (expiredSession) onSessionExpired?.();
        if (isGate) {
          onGateReset(text);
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
    [authModeRef, onClearGateError, onGateReset, onSessionExpired, ticketEditor],
  );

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
    if (activeAuth) {
      void loadTicketAudits(activeAuth, row.id);
    }
  }

  async function submitTicketUpdate() {
    if (!selectedTicket || !activeAuth || submittingTicket) return;
    const edit = ticketEditor.capture();
    const error = validateAgentTicketUpdate(ticketFormStatus, ticketFormNote);
    if (error) {
      setTicketFormError(error);
      return;
    }
    setSubmittingTicket(true);
    setTicketFormError(null);
    try {
      const updated = await updateAgentTicket(activeAuth, selectedTicket.id, {
        status: ticketFormStatus,
        expected_updated_at: selectedTicket.updated_at,
        handler_note: ticketFormNote.trim() || null,
      });
      if (!edit.sameList() || updated.id !== edit.id) return;
      setTickets((current) =>
        current.map((ticket) =>
          ticket.id === updated.id && ticket.updated_at === selectedTicket.updated_at
            ? updated
            : ticket,
        ),
      );
      if (edit.isCurrent()) {
        setSelectedTicket(updated);
        setTicketFormNote(updated.handler_note ?? '');
        void loadTicketAudits(activeAuth, updated.id);
      }
      if (ticketStatusFilter !== 'all' && updated.status !== ticketStatusFilter) {
        if (edit.isCurrent()) closeTicketDetail();
        await refreshTickets(activeAuth, ticketPage, ticketStatusFilter, true);
      }
    } catch (reason) {
      if (!edit.isCurrent()) return;
      const { isGate, expiredSession, text } = gateErrorMessage(
        reason,
        '状态更新失败',
        authModeRef.current,
      );
      if (expiredSession) onSessionExpired?.();
      if (isGate) {
        onGateReset(text);
      } else if (reason instanceof ApiError && reason.status === 409) {
        closeTicketDetail();
        const reload = refreshTickets(activeAuth, ticketPage, ticketStatusFilter);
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

  return {
    tickets,
    setTickets,
    ticketPage,
    setTicketPage,
    ticketTotal,
    setTicketTotal,
    ticketsLoaded,
    setTicketsLoaded,
    loadingTickets,
    setLoadingTickets,
    ticketsError,
    setTicketsError,
    ticketStatusFilter,
    setTicketStatusFilter,
    selectedTicket,
    ticketFormStatus,
    setTicketFormStatus,
    ticketFormNote,
    setTicketFormNote,
    ticketFormError,
    submittingTicket,
    ticketAuditLogs,
    ticketAbortRef,
    resetTicketsState,
    abortTicketsOnUnmount,
    refreshTickets,
    openTicketDetail,
    closeTicketDetail,
    submitTicketUpdate,
  };
}
