import { useCallback, useRef, useState } from 'react';

import {
  getAllowedClaimNextStatuses,
  isAgentClaimStatus,
  validateAgentClaimUpdate,
} from '../agentClaimState';
import {
  type AgentAuthCredential,
  ApiError,
  DEFAULT_PAGE_SIZE,
  listAgentClaimAuditLogs,
  listAgentClaimsPage,
  updateAgentClaim,
} from '../api';
import { loadValidPage } from '../paginationState';
import type {
  AgentAuditLogRecord,
  AgentClaim,
  ClaimStatus,
} from '../types';
import { createEditorScope } from '../workbenchState';
import {
  type ClaimStatusFilter,
  gateErrorMessage,
  type WorkbenchAuthMode,
} from './workbenchShared';

export function useAgentClaimsPanel(options: {
  activeAuth: AgentAuthCredential | null;
  authModeRef: React.MutableRefObject<WorkbenchAuthMode>;
  onGateReset: (message: string) => void;
  onSessionExpired?: () => void;
  onClearGateError: () => void;
}) {
  const { activeAuth, authModeRef, onGateReset, onSessionExpired, onClearGateError } = options;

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

  const [claimEditor] = useState(createEditorScope);
  const claimAbortRef = useRef<AbortController | null>(null);
  const claimAuditAbortRef = useRef<AbortController | null>(null);

  const resetClaimsState = useCallback(() => {
    claimEditor.reset();
    setSubmittingClaim(false);
    claimAbortRef.current?.abort();
    claimAuditAbortRef.current?.abort();
    claimAbortRef.current = null;
    claimAuditAbortRef.current = null;
    setLoadingClaims(false);
    setClaimStatusFilter('all');
    setClaims([]);
    setClaimsLoaded(false);
    setSelectedClaim(null);
    setClaimAuditLogs([]);
    setClaimsError(null);
    setClaimFormError(null);
  }, [claimEditor]);

  const abortClaimsOnUnmount = useCallback(() => {
    claimEditor.reset();
    claimAbortRef.current?.abort();
    claimAbortRef.current = null;
    claimAuditAbortRef.current?.abort();
    claimAuditAbortRef.current = null;
  }, [claimEditor]);

  const loadClaimAudits = useCallback(async (auth: AgentAuthCredential, claimId: string) => {
    claimAuditAbortRef.current?.abort();
    const controller = new AbortController();
    claimAuditAbortRef.current = controller;
    setClaimAuditLogs([]);
    try {
      const logs = await listAgentClaimAuditLogs(auth, claimId, controller.signal);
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

  const refreshClaims = useCallback(
    async (
      auth: AgentAuthCredential,
      targetPage = 1,
      status: ClaimStatusFilter = 'all',
      afterUpdate = false,
    ) => {
      if (!afterUpdate) claimEditor.changeList();
      const view = claimEditor.capture();
      claimAbortRef.current?.abort();
      const controller = new AbortController();
      claimAbortRef.current = controller;
      setLoadingClaims(true);
      setClaimsError(null);
      onClearGateError();
      try {
        const result = await loadValidPage(
          targetPage,
          (page) =>
            listAgentClaimsPage(
              auth,
              { page, page_size: DEFAULT_PAGE_SIZE },
              status,
              controller.signal,
            ),
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setClaims(result.items);
        setClaimTotal(result.total);
        setClaimPage(result.page);
        setClaimsLoaded(true);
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
        const { isGate, expiredSession, text } = gateErrorMessage(
          reason,
          '理赔列表加载失败',
          authModeRef.current,
        );
        if (expiredSession) onSessionExpired?.();
        if (isGate) {
          onGateReset(text);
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
    [authModeRef, claimEditor, onClearGateError, onGateReset, onSessionExpired],
  );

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
    setClaimFormAmount(row.approved_amount == null ? '' : String(row.approved_amount));
    setClaimFormNote(row.review_note ?? '');
    setClaimFormError(null);
    if (activeAuth) {
      void loadClaimAudits(activeAuth, row.id);
    }
  }

  async function submitClaimUpdate() {
    if (!selectedClaim || !activeAuth || submittingClaim) return;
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
      const updated = await updateAgentClaim(activeAuth, selectedClaim.id, {
        status: claimFormStatus,
        expected_updated_at: selectedClaim.updated_at,
        approved_amount: validated.amount,
        review_note: validated.reviewNote,
      });
      if (!edit.sameList() || updated.id !== edit.id) return;
      setClaims((current) =>
        current.map((claim) =>
          claim.id === updated.id && claim.updated_at === selectedClaim.updated_at
            ? updated
            : claim,
        ),
      );
      if (edit.isCurrent()) {
        setSelectedClaim(updated);
        setClaimFormAmount(updated.approved_amount == null ? '' : String(updated.approved_amount));
        setClaimFormNote(updated.review_note ?? '');
        void loadClaimAudits(activeAuth, updated.id);
      }
      if (claimStatusFilter !== 'all' && updated.status !== claimStatusFilter) {
        if (edit.isCurrent()) closeClaimDetail();
        await refreshClaims(activeAuth, claimPage, claimStatusFilter, true);
      }
    } catch (reason) {
      if (!edit.isCurrent()) return;
      const { isGate, expiredSession, text } = gateErrorMessage(
        reason,
        '理赔审核提交失败',
        authModeRef.current,
      );
      if (expiredSession) onSessionExpired?.();
      if (isGate) {
        onGateReset(text);
      } else if (reason instanceof ApiError && reason.status === 409) {
        closeClaimDetail();
        const reload = refreshClaims(activeAuth, claimPage, claimStatusFilter);
        const conflict = claimEditor.capture();
        await reload;
        if (conflict.sameList() && !claimEditor.capture().id) {
          setClaimsError(
            (errorMsg) => errorMsg ?? '该案件状态或审核内容已变化，未提交本次修改。请重新打开案件核对。',
          );
        }
      } else {
        setClaimFormError(text);
      }
    } finally {
      if (edit.isCurrent()) setSubmittingClaim(false);
    }
  }

  return {
    claims,
    setClaims,
    claimPage,
    setClaimPage,
    claimTotal,
    setClaimTotal,
    claimsLoaded,
    setClaimsLoaded,
    loadingClaims,
    setLoadingClaims,
    claimsError,
    setClaimsError,
    claimStatusFilter,
    setClaimStatusFilter,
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
    claimAbortRef,
    resetClaimsState,
    abortClaimsOnUnmount,
    refreshClaims,
    openClaimDetail,
    closeClaimDetail,
    submitClaimUpdate,
  };
}
