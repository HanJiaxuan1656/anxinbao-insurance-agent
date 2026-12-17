import {
  ArrowLeftOutlined,
  AuditOutlined,
  CheckCircleOutlined,
  CustomerServiceOutlined,
  DeleteOutlined,
  EditOutlined,
  FilePdfOutlined,
  FileProtectOutlined,
  MessageOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SendOutlined,
  ShoppingCartOutlined,
  StopOutlined,
  UserOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Drawer,
  Empty,
  Input,
  Modal,
  Pagination,
  Popconfirm,
  Select,
  Spin,
  Tag,
  Tooltip,
} from 'antd';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ComponentRef,
} from 'react';

import { attachInfoToLastAssistantMessage, normalizeAdditionalInfo } from './additionalInfo';
import {
  buildDecisionSubmission,
  decisionRecovery,
  withDraftEdits,
  canDeleteInsurancePlan,
  getPlanDeleteDisabledReason,
  getVisiblePendingInterrupt,
  handoffCategoryOptions,
  insurancePlanStatusColor,
  insurancePlanStatusLabel,
  isClaimInterrupt,
  isHandoffInterrupt,
  normalizeClaimDraftForm,
  normalizeHandoffDraftForm,
  removeTrailingEmptyAssistant,
  rollbackFailedDecision,
  shouldAcceptHistoryResult,
  validateClaimDraftForm,
  validateHandoffDraftForm,
  type ClaimDraftFormState,
} from './advisorState';
import {
  agentTicketStatusColor,
  agentTicketStatusLabel,
  formatAgentTicketTime,
} from './agentTicketState';
import {
  ApiError,
  createChatThread,
  deleteChatThread,
  deleteInsurancePlan,
  getChatHistory,
  getInsurancePlan,
  listChatThreadsPage,
  listHumanTickets,
  listInsurancePlans,
  listPolicies,
  parseInterrupt,
  renameChatThread,
  streamChat,
} from './api';
import { formatCategoryLabel } from './categoryLabels';
import { PlanChangeCard } from './PlanChangeCard';
import { MarkdownMessage } from './MarkdownMessage';
import type {
  AdditionalInfo,
  AuthSession,
  ChatInterrupt,
  ClaimCreatePayload,
  ClaimInterrupt,
  ClauseSource,
  HandoffInterrupt,
  HandoffTicketDraft,
  HumanTicket,
  InsurancePlan,
  PendingInterrupt,
  PlanInterrupt,
  PolicyRecord,
} from './types';
import type { ChatMessage, ChatThread } from './types';

interface AdvisorPageProps {
  initialInput: string;
  onPrefillConsumed: () => void;
  session: AuthSession;
  onBack: () => void;
  onGoProfile: () => void;
  onSessionExpired: () => void;
  onApplyProduct: (target: ApplyProductTarget) => void;
}

interface ApplyProductTarget {
  productId: string;
  planId: string;
  itemId: string;
}

export function AdvisorPage({ initialInput, onPrefillConsumed, session, onBack, onGoProfile, onSessionExpired, onApplyProduct }: AdvisorPageProps) {
  const [threads, setThreads] = useState<ChatThread[]>([]);
  const [threadPage, setThreadPage] = useState(1);
  const [threadTotal, setThreadTotal] = useState(0);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState(initialInput);
  useEffect(onPrefillConsumed, [onPrefillConsumed]);
  const [loadingThreads, setLoadingThreads] = useState(true);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [sending, setSending] = useState(false);
  const [creatingThread, setCreatingThread] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingInterrupt, setPendingInterrupt] = useState<PendingInterrupt | null>(null);
  const [renamingThread, setRenamingThread] = useState<ChatThread | null>(null);
  const [renameTitle, setRenameTitle] = useState('');
  const [rejectReasonOpen, setRejectReasonOpen] = useState(false);
  const [rejectReason, setRejectReason] = useState('');
  const [selectedSource, setSelectedSource] = useState<SelectedSource | null>(null);
  const [planItemStatuses, setPlanItemStatuses] = useState<Record<string, ProductPlanStatus>>({});
  const [ticketsDrawerOpen, setTicketsDrawerOpen] = useState(false);
  const [tickets, setTickets] = useState<HumanTicket[]>([]);
  const [loadingTickets, setLoadingTickets] = useState(false);
  const [ticketsError, setTicketsError] = useState<string | null>(null);
  const [plansDrawerOpen, setPlansDrawerOpen] = useState(false);
  const [plans, setPlans] = useState<InsurancePlan[]>([]);
  const [loadingPlans, setLoadingPlans] = useState(false);
  const [plansError, setPlansError] = useState<string | null>(null);
  const [deletingPlanId, setDeletingPlanId] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const composerRef = useRef<ComponentRef<typeof Input.TextArea> | null>(null);
  const instantScrollRef = useRef(false);
  const activeThreadIdRef = useRef<string | null>(null);
  const loadingMessagesRef = useRef(false);
  const chatAbortRef = useRef<AbortController | null>(null);
  const historyAbortRef = useRef<AbortController | null>(null);
  const ticketsAbortRef = useRef<AbortController | null>(null);
  const plansAbortRef = useRef<AbortController | null>(null);
  const historySeqRef = useRef(0);
  const createThreadAbortRef = useRef<AbortController | null>(null);
  const createThreadSeqRef = useRef(0);
  const threadSelectionSeqRef = useRef(0);
  const accessToken = session.accessToken;
  const visiblePendingInterrupt = getVisiblePendingInterrupt(pendingInterrupt, activeThreadId);
  const visibleInterrupt = visiblePendingInterrupt?.interrupt ?? null;
  const planIdsKey = useMemo(
    () => collectPlanIds(messages, visibleInterrupt).join('|'),
    [messages, visibleInterrupt],
  );

  useEffect(() => {
    activeThreadIdRef.current = activeThreadId;
  }, [activeThreadId]);

  const focusComposer = useCallback(() => {
    composerRef.current?.focus({ preventScroll: true });
  }, []);

  const stopGeneration = useCallback(() => {
    chatAbortRef.current?.abort();
    chatAbortRef.current = null;
  }, []);

  const cancelThreadCreation = useCallback(() => {
    createThreadSeqRef.current += 1;
    createThreadAbortRef.current?.abort();
    createThreadAbortRef.current = null;
    setCreatingThread(false);
  }, []);

  const handleStopGeneration = useCallback(() => {
    chatAbortRef.current?.abort('manual-stop');
    setSending(false);
    focusComposer();
  }, [focusComposer]);

  const abortAllRequests = useCallback(() => {
    stopGeneration();
    cancelThreadCreation();
    historyAbortRef.current?.abort();
    historyAbortRef.current = null;
    ticketsAbortRef.current?.abort();
    ticketsAbortRef.current = null;
    plansAbortRef.current?.abort();
    plansAbortRef.current = null;
  }, [cancelThreadCreation, stopGeneration]);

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

  function openPlansDrawer() {
    setPlansDrawerOpen(true);
    void loadInsurancePlans();
  }

  async function handleDeletePlan(planId: string) {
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
  }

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

  function openTicketsDrawer() {
    setTicketsDrawerOpen(true);
    void loadHumanTickets();
  }

  useEffect(() => abortAllRequests, [abortAllRequests]);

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

  const loadMessages = useCallback(async (threadId: string, edited?: PendingInterrupt) => {
    historyAbortRef.current?.abort();
    const controller = new AbortController();
    historyAbortRef.current = controller;
    const requestSeq = ++historySeqRef.current;

    loadingMessagesRef.current = true;
    setLoadingMessages(true);
    setError(null);
    try {
      const history = await getChatHistory(accessToken, threadId, controller.signal);
      if (
        !shouldAcceptHistoryResult({
          requestSeq,
          currentSeq: historySeqRef.current,
          threadId,
          activeThreadId: activeThreadIdRef.current,
          aborted: controller.signal.aborted,
        })
      ) {
        return;
      }
      instantScrollRef.current = true;
      setMessages(normalizeHistoryMessages(history.messages));
      const normalizedInterrupt = parseInterrupt(history.interrupt);
      const sameDraft = edited?.threadId === threadId && normalizedInterrupt?.draft_id
        && edited.interrupt.draft_id === normalizedInterrupt.draft_id;
      setPendingInterrupt(sameDraft ? edited : normalizedInterrupt ? { threadId, interrupt: normalizedInterrupt } : null);
      return true;
    } catch (reason) {
      if (isAbortError(reason) || controller.signal.aborted) return;
      if (isUnauthorized(reason)) {
        onSessionExpired();
        return;
      }
      if (
        requestSeq === historySeqRef.current &&
        activeThreadIdRef.current === threadId
      ) {
        setError(reason instanceof Error ? reason.message : '会话历史加载失败');
      }
    } finally {
      if (requestSeq === historySeqRef.current) {
        loadingMessagesRef.current = false;
        setLoadingMessages(false);
      }
    }
  }, [onSessionExpired, accessToken]);

  const openThread = useCallback(async (threadId: string) => {
    threadSelectionSeqRef.current += 1;
    cancelThreadCreation();
    if (activeThreadIdRef.current === threadId && !loadingMessagesRef.current) {
      focusComposer();
      return;
    }
    stopGeneration();
    historyAbortRef.current?.abort();
    setSending(false);
    setPendingInterrupt(null);
    setRejectReasonOpen(false);
    setRejectReason('');
    setSelectedSource(null);
    activeThreadIdRef.current = threadId;
    setActiveThreadId(threadId);
    setMessages([]);
    focusComposer();
    await loadMessages(threadId);
  }, [cancelThreadCreation, focusComposer, loadMessages, stopGeneration]);

  const createThread = useCallback(async () => {
    createThreadAbortRef.current?.abort();
    const controller = new AbortController();
    const requestSeq = ++createThreadSeqRef.current;
    createThreadAbortRef.current = controller;
    setCreatingThread(true);
    try {
      const thread = await createChatThread(accessToken, '保险咨询', controller.signal);
      if (controller.signal.aborted || requestSeq !== createThreadSeqRef.current) return null;
      setThreads((current) => [thread, ...current]);
      setThreadTotal((current) => current + 1);
      activeThreadIdRef.current = thread.id;
      setActiveThreadId(thread.id);
      setMessages([]);
      setPendingInterrupt(null);
      return thread;
    } catch (reason) {
      if (controller.signal.aborted || requestSeq !== createThreadSeqRef.current) return null;
      throw reason;
    } finally {
      if (createThreadAbortRef.current === controller) {
        createThreadAbortRef.current = null;
        setCreatingThread(false);
      }
    }
  }, [accessToken]);

  async function startNewThread() {
    threadSelectionSeqRef.current += 1;
    stopGeneration();
    historyAbortRef.current?.abort();
    historySeqRef.current += 1;
    loadingMessagesRef.current = false;
    setLoadingMessages(false);
    setSending(false);
    setError(null);
    setPendingInterrupt(null);
    setRejectReasonOpen(false);
    setRejectReason('');
    setSelectedSource(null);
    focusComposer();
    try {
      await createThread();
    } catch (reason) {
      if (isUnauthorized(reason)) {
        onSessionExpired();
        return;
      }
      setError(reason instanceof Error ? reason.message : '新建会话失败');
    }
  }

  async function renameThread() {
    if (!renamingThread) return;
    const title = renameTitle.trim();
    if (!title) return;
    setError(null);
    try {
      const updated = await renameChatThread(accessToken, renamingThread.id, title);
      setThreads((current) =>
        current.map((thread) => (thread.id === updated.id ? updated : thread)),
      );
      setRenamingThread(null);
      setRenameTitle('');
    } catch (reason) {
      if (isUnauthorized(reason)) {
        onSessionExpired();
        return;
      }
      setError(reason instanceof Error ? reason.message : '重命名会话失败');
    }
  }

  async function deleteThread(threadId: string) {
    setError(null);
    if (activeThreadId === threadId) {
      abortAllRequests();
      historySeqRef.current += 1;
      loadingMessagesRef.current = false;
      setLoadingMessages(false);
      setSending(false);
      setPendingInterrupt(null);
      setRejectReasonOpen(false);
      setRejectReason('');
      setSelectedSource(null);
    }
    try {
      await deleteChatThread(accessToken, threadId);
      const nextThreads = threads.filter((thread) => thread.id !== threadId);
      setThreads(nextThreads);
      if (activeThreadId === threadId) {
        const nextActive = nextThreads[0];
        activeThreadIdRef.current = nextActive?.id ?? null;
        setActiveThreadId(nextActive?.id ?? null);
        setMessages([]);
        setPendingInterrupt(null);
        if (nextActive) await loadMessages(nextActive.id);
      }
    } catch (reason) {
      if (isUnauthorized(reason)) {
        onSessionExpired();
        return;
      }
      setError(reason instanceof Error ? reason.message : '删除会话失败');
    }
  }

  const loadThreadPage = useCallback(
    async (targetPage: number, ignore: () => boolean) => {
      const selectionSeq = threadSelectionSeqRef.current;
      setLoadingThreads(true);
      setError(null);
      try {
        const result = await listChatThreadsPage(accessToken, {
          page: targetPage,
          page_size: 20,
        });
        if (ignore() || selectionSeq !== threadSelectionSeqRef.current) return;
        setThreadTotal(result.total);
        if (targetPage === 1 && result.items.length === 0) {
          await createThread();
          return;
        }
        setThreads(result.items);
        if (targetPage === 1 && result.items.length > 0) {
          activeThreadIdRef.current = result.items[0].id;
          setActiveThreadId(result.items[0].id);
          await loadMessages(result.items[0].id);
        }
      } catch (reason) {
        if (!ignore()) {
          if (isUnauthorized(reason)) {
            onSessionExpired();
            return;
          }
          setError(reason instanceof Error ? reason.message : '会话加载失败');
        }
      } finally {
        if (!ignore()) setLoadingThreads(false);
      }
    },
    [accessToken, createThread, loadMessages, onSessionExpired],
  );

  useEffect(() => {
    let ignore = false;
    void loadThreadPage(1, () => ignore);
    return () => {
      ignore = true;
    };
  }, [loadThreadPage]);

  function changeThreadPage(nextPage: number) {
    threadSelectionSeqRef.current += 1;
    setThreadPage(nextPage);
    void loadThreadPage(nextPage, () => false);
  }

  useLayoutEffect(() => {
    if (instantScrollRef.current) {
      const container = bottomRef.current?.parentElement;
      if (container) container.scrollTop = container.scrollHeight;
      instantScrollRef.current = false;
      return;
    }
    bottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [messages, sending, visiblePendingInterrupt]);

  useEffect(() => {
    const planIds = planIdsKey ? planIdsKey.split('|') : [];
    if (planIds.length === 0) {
      setPlanItemStatuses({});
      return;
    }

    const controller = new AbortController();
    async function refreshPlanItemStatuses() {
      try {
        const plans = await Promise.all(
          planIds.map((planId) => getInsurancePlan(accessToken, planId, controller.signal)),
        );
        if (!controller.signal.aborted) setPlanItemStatuses(mergePlanItemStatuses(plans));
      } catch (reason) {
        if (isAbortError(reason) || controller.signal.aborted) return;
        if (isUnauthorized(reason)) {
          onSessionExpired();
        }
      }
    }

    void refreshPlanItemStatuses();
    return () => {
      controller.abort();
    };
  }, [onSessionExpired, planIdsKey, accessToken]);

  async function sendMessage(overrideContent?: string) {
    if (overrideContent === undefined) {
      focusComposer();
    }
    const content = (overrideContent ?? input).trim();
    if (!content || sending || loadingThreads || createThreadAbortRef.current || loadingMessagesRef.current) return;
    historyAbortRef.current?.abort();
    historySeqRef.current += 1;
    if (overrideContent === undefined) {
      setInput('');
    }
    setSending(true);
    setError(null);
    setPendingInterrupt(null);
    const controller = new AbortController();
    chatAbortRef.current = controller;
    let threadId: string | null = activeThreadIdRef.current;
    try {
      if (!threadId) {
        const created = await createThread();
        if (!created || controller.signal.aborted || chatAbortRef.current !== controller) return;
        threadId = created.id;
      }
      const existingThread = threads.find((thread) => thread.id === threadId);
      const autoTitle =
        !existingThread || existingThread.title === '保险咨询'
          ? content.slice(0, 20)
          : null;

      setMessages((current) => [
        ...current,
        { role: 'user', content },
        { role: 'assistant', content: '' },
      ]);
      await streamChat(
        accessToken,
        threadId,
        { message: content },
        {
          onMessage: (chunk) => {
            if (!controller.signal.aborted && activeThreadIdRef.current === threadId) {
              appendAssistantChunk(chunk);
            }
          },
          onAdditionalInfo: (info) => {
            if (!controller.signal.aborted && activeThreadIdRef.current === threadId) {
              appendAdditionalInfo(info);
            }
          },
          onInterrupt: (interrupt) => {
            if (!controller.signal.aborted && activeThreadIdRef.current === threadId) {
              setPendingInterrupt({ threadId: threadId!, interrupt });
              removeEmptyAssistantMessage();
            }
          },
        },
        controller.signal,
      );
      if (autoTitle) {
        setThreads((current) =>
          current.map((thread) =>
            thread.id === threadId && thread.title === '保险咨询'
              ? { ...thread, title: autoTitle }
              : thread,
          ),
        );
        void renameChatThread(accessToken, threadId, autoTitle)
          .then((updated) => {
            setThreads((current) =>
              current.map((thread) => (thread.id === updated.id ? updated : thread)),
            );
          })
          .catch(() => undefined);
      }
    } catch (reason) {
      if (threadId !== null && activeThreadIdRef.current !== threadId) {
        return;
      }
      if (isAbortError(reason) || controller.signal.aborted) {
        removeEmptyAssistantMessage();
        return;
      }
      if (isUnauthorized(reason)) {
        onSessionExpired();
        return;
      }
      removeEmptyAssistantMessage();
      if (threadId && (!(reason instanceof ApiError) || reason.status >= 500 || reason.status === 409)) {
        const synced = await loadMessages(threadId);
        if (!synced || chatAbortRef.current !== controller) return;
      }
      setError(reason instanceof Error ? reason.message : '消息发送失败');
    } finally {
      if (chatAbortRef.current === controller) {
        chatAbortRef.current = null;
        setSending(false);
      }
    }
  }

  async function submitDecision(
    action: 'approve' | 'reject' | 'discard',
    reason?: string,
    handoffPayload?: HandoffTicketDraft,
    claimPayload?: ClaimCreatePayload,
  ) {
    const targetPending = getVisiblePendingInterrupt(
      pendingInterrupt,
      activeThreadIdRef.current,
    );
    if (!targetPending || sending || createThreadAbortRef.current || loadingMessagesRef.current) return;
    historyAbortRef.current?.abort();
    historySeqRef.current += 1;
    const threadId = targetPending.threadId;
    const { decision, userText } = buildDecisionSubmission(
      action,
      targetPending,
      reason,
      handoffPayload,
      claimPayload,
    );
    let receivedResponse = false;
    setPendingInterrupt(null);
    setSending(true);
    setError(null);
    focusComposer();
    const controller = new AbortController();
    chatAbortRef.current = controller;
    setMessages((current) => [
      ...current,
      { role: 'user', content: userText },
      { role: 'assistant', content: '' },
    ]);
    try {
      await streamChat(
        accessToken,
        threadId,
        { decision },
        {
          onMessage: (chunk) => {
            if (!controller.signal.aborted && activeThreadIdRef.current === threadId) {
              if (chunk) receivedResponse = true;
              appendAssistantChunk(chunk);
            }
          },
          onAdditionalInfo: (info) => {
            if (!controller.signal.aborted && activeThreadIdRef.current === threadId) {
              appendAdditionalInfo(info);
            }
          },
          onInterrupt: (interrupt) => {
            if (!controller.signal.aborted && activeThreadIdRef.current === threadId) {
              receivedResponse = true;
              setPendingInterrupt({ threadId, interrupt });
              removeEmptyAssistantMessage();
            }
          },
        },
        controller.signal,
      );
      if (action === 'approve') {
        if (isHandoffInterrupt(targetPending.interrupt)) {
          if (ticketsDrawerOpen) void loadHumanTickets();
        } else if (!isClaimInterrupt(targetPending.interrupt) && plansDrawerOpen) {
          void loadInsurancePlans();
        }
      }
    } catch (err) {
      if (activeThreadIdRef.current !== threadId) {
        return;
      }
      if (isUnauthorized(err)) {
        onSessionExpired();
        return;
      }
      if (chatAbortRef.current !== controller) return;
      const recovery = decisionRecovery(err instanceof ApiError ? err.code : undefined);
      const edited = withDraftEdits(targetPending, handoffPayload, claimPayload);
      setMessages((current) => rollbackFailedDecision({
        messages: current, pendingToRestore: edited, optimisticUserText: userText,
        receivedResponse, isStaleDraft: recovery === 'stale',
      }).messages);
      if (recovery === 'restore') {
        setPendingInterrupt(edited);
      } else {
        // 请求可能已经落库，先读取检查点，不能自动重发或盲目恢复旧卡。
        setPendingInterrupt(null);
        const synced = await loadMessages(threadId, recovery === 'sync' ? edited : undefined);
        if (!synced || activeThreadIdRef.current !== threadId) return;
        if (action === 'approve' && plansDrawerOpen) void loadInsurancePlans();
        if (action === 'approve' && ticketsDrawerOpen) void loadHumanTickets();
      }
      if (!controller.signal.aborted) {
        setError(err instanceof Error ? err.message : '操作未完整接收，请核对会话记录');
      }
    } finally {
      if (chatAbortRef.current === controller) {
        chatAbortRef.current = null;
        setSending(false);
      }
    }
  }

  function appendAssistantChunk(chunk: string) {
    setMessages((current) => {
      const next = [...current];
      const last = next[next.length - 1];
      if (last?.role === 'assistant') {
        next[next.length - 1] = { ...last, content: last.content + chunk };
      }
      return next;
    });
  }

  function appendAdditionalInfo(raw: unknown) {
    const info = normalizeAdditionalInfo(raw);
    setMessages((current) => attachInfoToLastAssistantMessage(current, info));
  }

  function removeEmptyAssistantMessage() {
    setMessages((current) => removeTrailingEmptyAssistant(current));
  }

  return (
    <div className="advisor-page">
      <header className="advisor-header">
        <div className="brand">
          <span className="brand__mark"><SafetyCertificateOutlined /></span>
          <span><strong>安心保</strong><small>智能顾问</small></span>
        </div>
        <div>
          <span>{session.user.displayName || session.user.username}</span>
          <Button icon={<FileProtectOutlined />} onClick={openPlansDrawer}>我的方案</Button>
          <Button icon={<AuditOutlined />} onClick={openTicketsDrawer}>人工工单</Button>
          <Button icon={<UserOutlined />} onClick={onGoProfile}>个人中心</Button>
          <Button icon={<ArrowLeftOutlined />} onClick={onBack}>返回商城</Button>
        </div>
      </header>
      <main className="advisor-workspace">
        <aside className="thread-panel">
          <Button block type="primary" icon={<PlusOutlined />} onClick={() => void startNewThread()}>
            新建咨询
          </Button>
          <div className="thread-list">
            {loadingThreads ? <Spin /> : null}
            {!loadingThreads && threads.length === 0 ? <Empty description="暂无会话" /> : null}
            {threads.map((thread) => (
              <div
                className={thread.id === activeThreadId ? 'thread-item is-active' : 'thread-item'}
                key={thread.id}
              >
                <button type="button" onClick={() => void openThread(thread.id)}>
                  <MessageOutlined />
                  <span className="thread-text">
                    <strong>{thread.title}</strong>
                    <small>{formatThreadTime(thread.created_at)}</small>
                  </span>
                </button>
                <div className="thread-actions">
                  <Button
                    type="text"
                    size="small"
                    icon={<EditOutlined />}
                    onClick={() => {
                      setRenamingThread(thread);
                      setRenameTitle(thread.title);
                    }}
                  />
                  <Popconfirm
                    title="删除会话"
                    description="删除后会同时清理该会话的历史状态。"
                    okText="删除"
                    cancelText="取消"
                    onConfirm={() => void deleteThread(thread.id)}
                  >
                    <Button type="text" danger size="small" icon={<DeleteOutlined />} />
                  </Popconfirm>
                </div>
              </div>
            ))}
          </div>
          <div className="thread-pagination">
            <Pagination
              current={threadPage}
              pageSize={20}
              total={threadTotal}
              size="small"
              showSizeChanger={false}
              onChange={changeThreadPage}
            />
          </div>
        </aside>

        <section className="chat-panel">
          {error ? (
            <Alert className="chat-alert" type="error" showIcon message={error}
              action={activeThreadId && <Button size="small" disabled={sending || loadingMessages}
                onClick={() => void loadMessages(activeThreadId)}>同步会话</Button>} />
          ) : null}
          <div className="chat-scroll">
            {loadingMessages ? (
              <div className="chat-loading"><Spin /></div>
            ) : messages.length === 0 ? (
              <div className="chat-empty">
                <CustomerServiceOutlined />
                <h1>你好，我是安心保智能顾问</h1>
                <p>告诉我你的年龄、职业、预算和关注的保障类型，我会协助你梳理保险方案。</p>
              </div>
            ) : (
              messages.map((message, index) => (
                <div className={`chat-message chat-message--${message.role}`} key={`${message.role}-${index}`}>
                  <div>
                    {message.content ? (
                      <MessageContent
                        message={message}
                        onSourceClick={(source, answerContent) =>
                          setSelectedSource({ source, answerContent })
                        }
                      />
                    ) : '正在整理回复...'}
                  </div>
                </div>
              ))
            )}
            {visibleInterrupt && !loadingMessages ? (
              isHandoffInterrupt(visibleInterrupt) ? (
                <HandoffConfirmCard
                  key={`handoff-${visibleInterrupt.draft_id ?? 'draft'}`}
                  interrupt={visibleInterrupt}
                  loading={sending}
                  onApprove={(payload) => void submitDecision('approve', undefined, payload)}
                  onDiscard={() => void submitDecision('discard')}
                />
              ) : isClaimInterrupt(visibleInterrupt) ? (
                <ClaimConfirmCard
                  key={`claim-${visibleInterrupt.draft_id ?? 'draft'}`}
                  accessToken={accessToken}
                  interrupt={visibleInterrupt}
                  loading={sending}
                  onSessionExpired={onSessionExpired}
                  onApprove={(payload) =>
                    void submitDecision('approve', undefined, undefined, payload)
                  }
                  onDiscard={() => void submitDecision('discard')}
                />
              ) : (
                <PlanInterruptCard
                  interrupt={visibleInterrupt}
                  loading={sending}
                  onApprove={() => void submitDecision('approve')}
                  onReject={() => {
                    setRejectReason('');
                    setRejectReasonOpen(true);
                  }}
                  onDiscard={() => void submitDecision('discard')}
                  onApplyProduct={onApplyProduct}
                  planItemStatuses={planItemStatuses}
                />
              )
            ) : null}
            <div ref={bottomRef} />
          </div>
          <div className="chat-composer">
            {/* 不在发送或加载时禁用输入框，避免浏览器强制失焦导致用户无法连续提问 */}
            <Input.TextArea
              ref={composerRef}
              value={input}
              autoFocus
              autoSize={{ minRows: 1, maxRows: 4 }}
              placeholder="描述你的保险需求，例如：30岁，有医保，预算每年3000元，想配置医疗险和重疾险"
              onChange={(event) => setInput(event.target.value)}
              onPressEnter={(event) => {
                if (!event.shiftKey) {
                  event.preventDefault();
                  void sendMessage();
                }
              }}
            />
            {sending ? (
              <Button danger icon={<StopOutlined />} onClick={handleStopGeneration}>
                停止
              </Button>
            ) : (
              <Button
                type="primary"
                icon={<SendOutlined />}
                disabled={loadingThreads || creatingThread || loadingMessages}
                onClick={() => void sendMessage()}
              >
                发送
              </Button>
            )}
          </div>
        </section>
      </main>
      <Modal
        open={renamingThread !== null}
        title="重命名会话"
        okText="保存"
        cancelText="取消"
        onOk={() => void renameThread()}
        onCancel={() => {
          setRenamingThread(null);
          setRenameTitle('');
        }}
      >
        <Input
          value={renameTitle}
          maxLength={80}
          placeholder="请输入会话名称"
          onChange={(event) => setRenameTitle(event.target.value)}
          onPressEnter={() => void renameThread()}
        />
      </Modal>
      <Modal
        open={rejectReasonOpen}
        title="继续调整方案"
        okText="提交"
        cancelText="返回"
        okButtonProps={{ disabled: !rejectReason.trim() }}
        onOk={() => {
          setRejectReasonOpen(false);
          void submitDecision('reject', rejectReason);
        }}
        onCancel={() => setRejectReasonOpen(false)}
      >
        <Input.TextArea
          value={rejectReason}
          autoSize={{ minRows: 3, maxRows: 5 }}
          maxLength={200}
          showCount
          placeholder="请填写调整方向，例如：预算降到 2000 元以内，或换成不含轻症责任的方案"
          onChange={(event) => setRejectReason(event.target.value)}
        />
      </Modal>
      <Drawer
        open={selectedSource !== null}
        title="条款引用"
        width={680}
        onClose={() => setSelectedSource(null)}
      >
        {selectedSource ? (
          <ClauseSourceDetail
            answerContent={selectedSource.answerContent}
            source={selectedSource.source}
          />
        ) : null}
      </Drawer>
      <Drawer
        open={ticketsDrawerOpen}
        title="人工服务工单"
        width={460}
        onClose={() => setTicketsDrawerOpen(false)}
        extra={
          <Button
            type="text"
            icon={<ReloadOutlined />}
            aria-label="刷新工单"
            onClick={() => void loadHumanTickets()}
          />
        }
      >
        {loadingTickets ? <div className="chat-loading"><Spin /></div> : null}
        {ticketsError ? <Alert type="error" showIcon message={ticketsError} /> : null}
        {!loadingTickets && !ticketsError && tickets.length === 0 ? (
          <Empty description="暂无人工服务工单" />
        ) : null}
        <div className="ticket-list">
          {tickets.map((ticket) => (
            <div className="ticket-item" key={ticket.id}>
              <div className="ticket-item__top">
                <strong>{ticket.category}</strong>
                <Tag color={agentTicketStatusColor(ticket.status)}>
                  {agentTicketStatusLabel(ticket.status)}
                </Tag>
              </div>
              <p>{ticket.reason}</p>
              <dl>
                <div>
                  <dt>工单编号</dt>
                  <dd title={ticket.id}>{ticket.id.slice(0, 8)}</dd>
                </div>
                <div>
                  <dt>提交时间</dt>
                  <dd>{formatThreadTime(ticket.created_at)}</dd>
                </div>
                {ticket.contact_name ? (
                  <div>
                    <dt>联系人</dt>
                    <dd>{ticket.contact_name}</dd>
                  </div>
                ) : null}
                {ticket.contact_phone ? (
                  <div>
                    <dt>联系电话</dt>
                    <dd>{ticket.contact_phone}</dd>
                  </div>
                ) : null}
                {ticket.policy_no ? (
                  <div>
                    <dt>关联保单号</dt>
                    <dd>{ticket.policy_no}</dd>
                  </div>
                ) : null}
                {ticket.preferred_time ? (
                  <div>
                    <dt>方便联系时间</dt>
                    <dd>{ticket.preferred_time}</dd>
                  </div>
                ) : null}
                {ticket.handled_at ? (
                  <div>
                    <dt>最近处理时间</dt>
                    <dd>{formatAgentTicketTime(ticket.handled_at)}</dd>
                  </div>
                ) : null}
                {ticket.handler_note ? (
                  <div className="ticket-item__wide">
                    <dt>客服处理说明</dt>
                    <dd>{ticket.handler_note}</dd>
                  </div>
                ) : null}
              </dl>
              <small>手机号与保单号在接口返回时已脱敏</small>
            </div>
          ))}
        </div>
      </Drawer>
      <Drawer
        open={plansDrawerOpen}
        title="我的保险方案"
        width={560}
        onClose={() => setPlansDrawerOpen(false)}
        extra={
          <Button
            type="text"
            icon={<ReloadOutlined />}
            aria-label="刷新方案"
            onClick={() => void loadInsurancePlans()}
          />
        }
      >
        {loadingPlans ? <div className="chat-loading"><Spin /></div> : null}
        {plansError ? (
          <Alert
            className="saved-plan-alert"
            type="error"
            showIcon
            message={plansError}
          />
        ) : null}
        {!loadingPlans && !plansError && plans.length === 0 ? (
          <Empty description="暂无已保存的保险方案，可以在对话中让顾问为你配置并保存方案" />
        ) : null}
        <div className="saved-plan-list">
          {plans.map((plan) => {
            const deletable = canDeleteInsurancePlan(plan);
            const deleteDisabledReason = getPlanDeleteDisabledReason(plan);
            return (
              <div className="saved-plan-card" key={plan.id}>
                <div className="saved-plan-card__top">
                  <div className="saved-plan-card__title">
                    <strong>{plan.plan_name}</strong>
                    <Tag color={insurancePlanStatusColor(plan.status)}>
                      {insurancePlanStatusLabel(plan.status)}
                    </Tag>
                  </div>
                  {deletable ? (
                    <Popconfirm
                      title="删除保险方案"
                      description="确认删除该未投保方案吗？删除后无法恢复。"
                      okText="删除"
                      cancelText="取消"
                      okButtonProps={{ danger: true }}
                      onConfirm={() => void handleDeletePlan(plan.id)}
                    >
                      <Button
                        type="text"
                        danger
                        size="small"
                        icon={<DeleteOutlined />}
                        loading={deletingPlanId === plan.id}
                      >
                        删除方案
                      </Button>
                    </Popconfirm>
                  ) : (
                    <Tooltip title={deleteDisabledReason ?? '当前方案不可删除'}>
                      <Button
                        type="text"
                        size="small"
                        icon={<DeleteOutlined />}
                        disabled
                      >
                        不可删除
                      </Button>
                    </Tooltip>
                  )}
                </div>
                <div className="saved-plan-card__meta">
                  <span>保存时间：{formatThreadTime(plan.created_at)}</span>
                  <span>产品数：{plan.items.length} 款</span>
                  {plan.annual_premium_budget !== null &&
                  plan.annual_premium_budget !== undefined ? (
                    <span>年缴参考：¥{textOf(plan.annual_premium_budget)} / 年</span>
                  ) : null}
                </div>
                {plan.summary ? (
                  <p className="saved-plan-card__summary">{plan.summary}</p>
                ) : null}
                <div className="saved-plan-items">
                  {plan.items.map((item) => (
                    <div className="plan-item" key={item.id}>
                      <div className="plan-item__top">
                        <strong>{item.product_name}</strong>
                        <span>{formatCategoryLabel(item.category)}</span>
                      </div>
                      {item.annual_premium_budget !== null &&
                      item.annual_premium_budget !== undefined ? (
                        <small>预算参考：¥{textOf(item.annual_premium_budget)} / 年</small>
                      ) : null}
                      {item.recommendation_reason ? (
                        <p>{item.recommendation_reason}</p>
                      ) : null}
                      <ProductStatusAction
                        productId={String(item.product_id)}
                        planId={plan.id}
                        itemId={item.id}
                        status={productPlanStatus(item.status) ?? 'uninsured'}
                        onApplyProduct={onApplyProduct}
                      />
                    </div>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      </Drawer>
    </div>
  );
}

interface HandoffConfirmCardProps {
  interrupt: HandoffInterrupt;
  loading: boolean;
  onApprove: (payload: HandoffTicketDraft) => void;
  onDiscard: () => void;
}

function HandoffConfirmCard({
  interrupt,
  loading,
  onApprove,
  onDiscard,
}: HandoffConfirmCardProps) {
  const [draft, setDraft] = useState<HandoffTicketDraft>(() =>
    normalizeHandoffDraftForm(interrupt.ticket),
  );
  const [formError, setFormError] = useState<string | null>(null);
  const categoryOptions = useMemo(
    () => handoffCategoryOptions(draft.category),
    [draft.category],
  );

  function update<K extends keyof HandoffTicketDraft>(
    field: K,
    value: HandoffTicketDraft[K],
  ) {
    setDraft((current) => ({ ...current, [field]: value }));
    setFormError(null);
  }

  function submit() {
    const normalized = normalizeHandoffDraftForm(draft);
    const errorText = validateHandoffDraftForm(normalized);
    if (errorText) {
      setFormError(errorText);
      return;
    }
    setDraft(normalized);
    onApprove(normalized);
  }

  return (
    <div className="plan-interrupt handoff-interrupt">
      <div className="plan-interrupt__header">
        <div>
          <span>人工服务确认</span>
          <h3>{interrupt.confirm_info}</h3>
        </div>
        <CustomerServiceOutlined />
      </div>
      <div className="handoff-form">
        {formError ? <Alert type="error" showIcon message={formError} /> : null}
        <label>
          <span>咨询类型</span>
          <Select
            value={draft.category}
            options={categoryOptions.map((category) => ({
              value: category,
              label: category,
            }))}
            onChange={(value) => update('category', value)}
          />
        </label>
        <label>
          <span>联系姓名</span>
          <Input
            value={draft.contact_name}
            maxLength={100}
            placeholder="请填写联系姓名"
            onChange={(event) => update('contact_name', event.target.value)}
          />
        </label>
        <label>
          <span>联系电话</span>
          <Input
            value={draft.contact_phone}
            maxLength={40}
            placeholder="6 至 20 位数字，可含 +-() 和空格"
            onChange={(event) => update('contact_phone', event.target.value)}
          />
        </label>
        <label>
          <span>关联保单号（可选）</span>
          <Input
            value={draft.policy_no ?? ''}
            maxLength={80}
            placeholder="如有保单号可一并提供"
            onChange={(event) => update('policy_no', event.target.value || null)}
          />
        </label>
        <label>
          <span>方便联系时间（可选）</span>
          <Input
            value={draft.preferred_time ?? ''}
            maxLength={100}
            placeholder="例如：工作日下午"
            onChange={(event) => update('preferred_time', event.target.value || null)}
          />
        </label>
        <label className="handoff-form__wide">
          <span>遇到的问题</span>
          <Input.TextArea
            value={draft.reason}
            autoSize={{ minRows: 2, maxRows: 5 }}
            maxLength={2000}
            showCount
            placeholder="请描述您遇到的具体问题或诉求"
            onChange={(event) => update('reason', event.target.value)}
          />
        </label>
      </div>
      <div className="plan-actions">
        <Button
          type="primary"
          icon={<CheckCircleOutlined />}
          loading={loading}
          disabled={!interrupt.action.includes('approve')}
          onClick={submit}
        >
          确认提交工单
        </Button>
        <Button
          danger
          icon={<StopOutlined />}
          disabled={loading || !interrupt.action.includes('discard')}
          onClick={onDiscard}
        >
          暂不提交
        </Button>
      </div>
    </div>
  );
}

interface ClaimConfirmCardProps {
  accessToken: string;
  interrupt: ClaimInterrupt;
  loading: boolean;
  onSessionExpired: () => void;
  onApprove: (payload: ClaimCreatePayload) => void;
  onDiscard: () => void;
}

function ClaimConfirmCard({
  accessToken,
  interrupt,
  loading,
  onSessionExpired,
  onApprove,
  onDiscard,
}: ClaimConfirmCardProps) {
  const [form, setForm] = useState<ClaimDraftFormState>(() =>
    normalizeClaimDraftForm(interrupt.claim),
  );
  const [policies, setPolicies] = useState<PolicyRecord[]>([]);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    listPolicies(accessToken, controller.signal)
      .then((loaded) => {
        if (!controller.signal.aborted) {
          setPolicies(loaded.filter((item) => item.status === 'active' || (item.status === 'expired' && item.expires_at)));
        }
      })
      .catch((reason) => {
        if (isAbortError(reason) || controller.signal.aborted) return;
        if (isUnauthorized(reason)) onSessionExpired();
      });
    return () => controller.abort();
  }, [accessToken, onSessionExpired]);

  const policyOptions = useMemo(() => {
    const options = policies.map((policy) => ({
      value: policy.id,
      label: `${policy.product_name}（${policy.policy_number}）${policy.status === 'expired' ? ' 已到期·补报' : ''}`,
    }));
    const currentId = form.policy_id.trim();
    if (currentId && !options.some((opt) => opt.value === currentId)) {
      const draftLabel = interrupt.claim.product_name
        ? `${interrupt.claim.product_name}（${interrupt.claim.policy_number ?? currentId.slice(0, 8)}）`
        : currentId;
      options.unshift({ value: currentId, label: draftLabel });
    }
    return options;
  }, [form.policy_id, interrupt.claim.policy_number, interrupt.claim.product_name, policies]);

  const selectedPolicy = useMemo(
    () => policies.find((item) => item.id === form.policy_id),
    [form.policy_id, policies],
  );

  function submit() {
    if (selectedPolicy?.status === 'expired' && !form.incident_at) {
      setFormError('补报已到期保单时，请填写保障期内的出险时间');
      return;
    }
    const validated = validateClaimDraftForm(form);
    if (validated.error || !validated.payload) {
      setFormError(validated.error ?? '请检查理赔申请信息');
      return;
    }
    onApprove(validated.payload);
  }

  return (
    <div className="plan-interrupt handoff-interrupt">
      <div className="plan-interrupt__header">
        <div>
          <span>理赔申请确认</span>
          <h3>{interrupt.confirm_info}</h3>
        </div>
        <AuditOutlined />
      </div>
      <div className="handoff-form">
        {formError ? <Alert type="error" showIcon message={formError} /> : null}
        <label className="handoff-form__wide">
          <span>关联保单</span>
          <Select
            value={form.policy_id || undefined}
            placeholder="请选择理赔保单"
            options={policyOptions}
            onChange={(value) => {
              setForm((current) => ({ ...current, policy_id: value }));
              setFormError(null);
            }}
          />
          {(selectedPolicy?.insurer ?? interrupt.claim.insurer) ? (
            <small className="claim-policy-meta">
              承保公司：{selectedPolicy?.insurer ?? interrupt.claim.insurer}
              {(selectedPolicy?.category ?? interrupt.claim.claim_type)
                ? ` · 险种：${formatCategoryLabel(selectedPolicy?.category ?? interrupt.claim.claim_type)}`
                : ''}
            </small>
          ) : null}
        </label>
        <label>
          <span>出险时间（北京时间，补报必填）</span>
          <Input type="datetime-local" step={1} value={form.incident_at ?? ''} onChange={(event) => {
            setForm((current) => ({ ...current, incident_at: event.target.value }));
            setFormError(null);
          }} />
        </label>
        <label>
          <span>申请理赔金额（元，可选）</span>
          <Input
            value={form.amount}
            placeholder="例如：1200.00，不确定可留空"
            onChange={(event) => {
              setForm((current) => ({ ...current, amount: event.target.value }));
              setFormError(null);
            }}
          />
        </label>
        <label className="handoff-form__wide">
          <span>出险及理赔说明</span>
          <Input.TextArea
            value={form.description}
            autoSize={{ minRows: 2, maxRows: 5 }}
            maxLength={1000}
            showCount
            placeholder="请简述就诊医院、出险时间、事故经过或理赔诉求"
            onChange={(event) => {
              setForm((current) => ({ ...current, description: event.target.value }));
              setFormError(null);
            }}
          />
        </label>
      </div>
      <div className="plan-actions">
        <Button
          type="primary"
          icon={<CheckCircleOutlined />}
          loading={loading}
          disabled={!interrupt.action.includes('approve')}
          onClick={submit}
        >
          确认提交理赔
        </Button>
        <Button
          danger
          icon={<StopOutlined />}
          disabled={loading || !interrupt.action.includes('discard')}
          onClick={onDiscard}
        >
          暂不提交
        </Button>
      </div>
    </div>
  );
}

interface PlanInterruptCardProps {
  interrupt: PlanInterrupt;
  loading: boolean;
  onApprove: () => void;
  onReject: () => void;
  onDiscard: () => void;
  onApplyProduct: (target: ApplyProductTarget) => void;
  planItemStatuses: Record<string, ProductPlanStatus>;
}

function MessageContent({
  message,
  onSourceClick,
}: {
  message: ChatMessage;
  onSourceClick: (source: ClauseSource, answerContent: string) => void;
}) {
  const sources = extractClauseSources(message.additionalInfo);
  const sourceRefs = buildSourceRefs(message.content, sources);
  const sourceById = new Map(sources.map((source) => [source.source_id, source]));
  return (
    <>
      <MarkdownMessage
        content={message.content}
        sourceRefs={sourceRefs.map((item) => ({ sourceId: item.source.source_id, number: item.number }))}
        onSourceClick={(sourceId) => {
          const source = sourceById.get(sourceId);
          if (source) onSourceClick(source, message.content);
        }}
      />
      {sourceRefs.length ? (
        <div className="source-list">
          <strong>引用来源</strong>
          {sourceRefs.map((item) => (
            <button
              key={item.source.source_id}
              type="button"
              onClick={() => onSourceClick(item.source, message.content)}
            >
              <span>[{item.number}]</span>
              <FilePdfOutlined />
              <span>{sourceReferenceLabel(item.source)}</span>
            </button>
          ))}
        </div>
      ) : null}
    </>
  );
}

function extractClauseSources(info: AdditionalInfo[] | undefined): ClauseSource[] {
  return (info ?? [])
    .filter((item): item is Extract<AdditionalInfo, { type: 'clause_sources' }> =>
      item.type === 'clause_sources',
    )
    .flatMap((item) => item.sources);
}

function buildSourceRefs(content: string, sources: ClauseSource[]) {
  return sources
    .map((source) => {
      const index = findSourceIndex(content, source.source_id);
      return index >= 0 ? { source, index } : null;
    })
    .filter((item): item is { source: ClauseSource; index: number } => item !== null)
    .sort((left, right) => left.index - right.index)
    .map((item, index) => ({ ...item, number: index + 1 }));
}

function findSourceIndex(content: string, sourceId: string): number {
  const pattern = new RegExp(`\\[?${escapeRegExp(sourceId)}\\]?`);
  return content.search(pattern);
}

interface SelectedSource {
  source: ClauseSource;
  answerContent: string;
}

function ClauseSourceDetail({
  source,
  answerContent,
}: {
  source: ClauseSource;
  answerContent: string;
}) {
  const highlightedBlocks = buildHighlightedBlocks(answerContent, source);
  return (
    <div className="clause-source-detail">
      <div className="clause-source-header">
        <FilePdfOutlined />
        <div>
          <h3>{documentName(source)}</h3>
          <dl>
            {source.clause_no ? (
              <div>
                <dt>注册号</dt>
                <dd>{source.clause_no}</dd>
              </div>
            ) : null}
            {source.section_path ? (
              <div>
                <dt>章节</dt>
                <dd>
                  <SectionPath value={source.section_path} />
                </dd>
              </div>
            ) : null}
          </dl>
        </div>
      </div>
      {source.content ? (
        <div className="clause-source-content">
          <MarkdownMessage
            content={source.content}
            shouldHighlightBlock={(text) => highlightedBlocks.has(normalizeText(text))}
          />
        </div>
      ) : null}
    </div>
  );
}

function SectionPath({ value }: { value: unknown }) {
  const parts = sectionPathParts(value);
  if (parts.length === 0) return null;
  return (
    <div className="section-path">
      {parts.map((part, index) => (
        <span key={`${part}-${index}`}>{part}</span>
      ))}
    </div>
  );
}

function sourceReferenceLabel(source: ClauseSource): string {
  const registration = source.clause_no ? ` 注册号：${source.clause_no}` : '';
  return `${documentName(source)}${registration}`;
}

function documentName(source: ClauseSource): string {
  return source.clause_name || source.document_name || source.source_id;
}

function sectionPathParts(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value.map((item) => textOf(item).trim()).filter(Boolean);
  }
  return textOf(value)
    .split(/\s*[>/／|]\s*|\s{2,}/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function buildHighlightedBlocks(answerContent: string, source: ClauseSource): Set<string> {
  const referenceSentence = findReferenceSentence(answerContent, source.source_id);
  const content = source.content ?? '';
  if (!referenceSentence || !content) return new Set();

  const paragraphs = content
    .split(/\n{2,}/)
    .map((item) => item.trim())
    .filter((item) => item && !item.startsWith('#'));
  const scored = paragraphs
    .map((paragraph) => ({
      paragraph,
      score: textSimilarity(referenceSentence, paragraph),
    }))
    .filter((item) => item.score >= 0.08)
    .sort((left, right) => right.score - left.score)
    .slice(0, 2);
  return new Set(scored.map((item) => normalizeText(item.paragraph)));
}

function findReferenceSentence(content: string, sourceId: string): string | null {
  const normalized = content.replace(/\n+/g, ' ');
  const pattern = new RegExp(`[^。！？.!?]*\\[?${escapeRegExp(sourceId)}\\]?[^。！？.!?]*[。！？.!?]?`);
  const match = normalized.match(pattern);
  return match?.[0]?.replace(new RegExp(`\\[?${escapeRegExp(sourceId)}\\]?`, 'g'), '').trim() || null;
}

function textSimilarity(left: string, right: string): number {
  const leftTokens = significantTokens(left);
  const rightTokens = significantTokens(right);
  if (leftTokens.size === 0 || rightTokens.size === 0) return 0;
  let overlap = 0;
  for (const token of leftTokens) {
    if (rightTokens.has(token)) overlap += 1;
  }
  return overlap / Math.sqrt(leftTokens.size * rightTokens.size);
}

function significantTokens(text: string): Set<string> {
  const normalized = normalizeText(text);
  const tokens = new Set<string>();
  for (const match of normalized.matchAll(/[\u4e00-\u9fa5]{2,}|[a-zA-Z0-9]{2,}/g)) {
    const token = match[0].toLowerCase();
    if (!STOP_WORDS.has(token)) tokens.add(token);
  }
  return tokens;
}

function normalizeText(text: string): string {
  return text.replace(/\s+/g, ' ').trim();
}

const STOP_WORDS = new Set([
  '保险',
  '条款',
  '产品',
  '可以',
  '如果',
  '以及',
  '或者',
  '这个',
  '该款',
  '相关',
  '责任',
  '保障',
]);

function PlanInterruptCard({
  interrupt,
  loading,
  onApprove,
  onReject,
  onDiscard,
  onApplyProduct,
  planItemStatuses,
}: PlanInterruptCardProps) {
  if (interrupt.change) {
    return <PlanChangeCard change={interrupt.change} title={interrupt.confirm_info}
      replacement={interrupt.plan} loading={loading} onApprove={onApprove} onDiscard={onDiscard} />;
  }
  const items = extractPlanItems(interrupt.plan);
  const planId = planIdOf(interrupt.plan);
  return (
    <div className="plan-interrupt">
      <div className="plan-interrupt__header">
        <div>
          <span>方案确认</span>
          <h3>{interrupt.confirm_info}</h3>
        </div>
        <SafetyCertificateOutlined />
      </div>
      <PlanSummary plan={interrupt.plan} itemCount={items.length} />
      {items.length ? (
        <div className="plan-items">
          {items.map((item, index) => {
            const status = productPlanStatus(item.status);
            const productId = productIdOf(item);
            const itemPlanId = textOf(item.plan_id).trim() || planId;
            const itemId = textOf(item.id).trim() || null;
            const displayStatus = itemId ? planItemStatuses[itemId] ?? status : status;
            return (
              <div className="plan-item" key={textOf(item.id ?? item.product_id ?? index)}>
              <div className="plan-item__top">
                <strong>{textOf(item.name ?? item.product_name ?? `产品 ${index + 1}`)}</strong>
                <span>{formatCategoryLabel(item.category ?? item.insurance_category)}</span>
              </div>
              {item.annual_premium_budget ? (
                <small>预算参考：¥{textOf(item.annual_premium_budget)} / 年</small>
              ) : null}
              {item.recommendation_reason || item.reason ? (
                <p>{textOf(item.recommendation_reason ?? item.reason)}</p>
              ) : null}
              {displayStatus ? (
                <ProductStatusAction
                  productId={productId}
                  planId={itemPlanId}
                  itemId={itemId}
                  status={displayStatus}
                  onApplyProduct={onApplyProduct}
                />
              ) : null}
              </div>
            );
          })}
        </div>
      ) : (
        <pre>{JSON.stringify(interrupt.plan, null, 2)}</pre>
      )}
      <div className="plan-actions">
        <Button
          type="primary"
          icon={<CheckCircleOutlined />}
          loading={loading}
          disabled={!interrupt.action.includes('approve')}
          onClick={onApprove}
        >
          确认保存方案
        </Button>
        <Button
          icon={<EditOutlined />}
          disabled={loading || !interrupt.action.includes('reject')}
          onClick={onReject}
        >
          继续调整
        </Button>
        <Button
          danger
          icon={<StopOutlined />}
          disabled={loading || !interrupt.action.includes('discard')}
          onClick={onDiscard}
        >
          暂不生成方案
        </Button>
      </div>
    </div>
  );
}

type ProductPlanStatus = 'uninsured' | 'applying' | 'insured';

const PRODUCT_STATUS_LABELS: Record<ProductPlanStatus, string> = {
  uninsured: '未投保',
  applying: '投保中',
  insured: '已投保',
};

function productPlanStatus(value: unknown): ProductPlanStatus | null {
  const status = textOf(value).toLowerCase();
  if (status === 'uninsured' || status === 'applying' || status === 'insured') return status;
  return null;
}

function productIdOf(record: Record<string, unknown>): string | null {
  const productId = textOf(record.product_id).trim();
  return productId || null;
}

function planIdOf(plan: unknown): string | null {
  if (!plan || typeof plan !== 'object') return null;
  const planId = textOf((plan as Record<string, unknown>).id).trim();
  return planId || null;
}

function collectPlanIds(messages: ChatMessage[], interrupt: ChatInterrupt | null): string[] {
  const planIds = new Set<string>();
  messages.forEach((message) => {
    (message.additionalInfo ?? []).forEach((info) => {
      if (info.type !== 'products') return;
      info.products.forEach((product) => {
        addPlanId(planIds, product.plan_id);
      });
    });
  });
  if (interrupt && 'plan' in interrupt) {
    addPlanId(planIds, planIdOf(interrupt.plan));
    extractPlanItems(interrupt.plan).forEach((item) => addPlanId(planIds, item.plan_id));
  }
  return Array.from(planIds).sort();
}

function mergePlanItemStatuses(plans: unknown[]): Record<string, ProductPlanStatus> {
  const statuses: Record<string, ProductPlanStatus> = {};
  plans.forEach((plan) => {
    extractPlanItems(plan).forEach((item) => {
      const itemId = textOf(item.id).trim();
      const status = productPlanStatus(item.status);
      if (itemId && status) statuses[itemId] = status;
    });
  });
  return statuses;
}

function addPlanId(target: Set<string>, value: unknown) {
  const planId = textOf(value).trim();
  if (planId) target.add(planId);
}

function ProductStatusAction({
  productId,
  planId,
  itemId,
  status,
  onApplyProduct,
}: {
  productId: string | null;
  planId: string | null;
  itemId: string | null;
  status: ProductPlanStatus;
  onApplyProduct: (target: ApplyProductTarget) => void;
}) {
  const canApply = status !== 'insured' && productId !== null && planId !== null && itemId !== null;
  return (
    <div className="product-status-row">
      <span className={`product-status product-status--${status}`}>
        {PRODUCT_STATUS_LABELS[status]}
      </span>
      {status === 'insured' ? (
        <span className="product-status-note">已完成投保</span>
      ) : (
        <Button
          size="small"
          type={status === 'uninsured' ? 'primary' : 'default'}
          icon={<ShoppingCartOutlined />}
          disabled={!canApply}
          onClick={() => {
            if (productId && planId && itemId) onApplyProduct({ productId, planId, itemId });
          }}
        >
          {status === 'uninsured' ? '去投保' : '继续投保'}
        </Button>
      )}
    </div>
  );
}

function PlanSummary({ plan, itemCount }: { plan: unknown; itemCount: number }) {
  if (!plan || typeof plan !== 'object') return null;
  const record = plan as Record<string, unknown>;
  const name = record.name ?? record.plan_name ?? record.title;
  const summary = record.summary ?? record.budget_note ?? record.recommendation_reason;
  const budget = record.annual_premium_budget;
  if (!name && !summary && !budget && itemCount === 0) return null;
  return (
    <div className="plan-summary">
      <div>
        {name ? <strong>{textOf(name)}</strong> : null}
        {summary ? <p>{textOf(summary)}</p> : null}
      </div>
      <dl>
        <div>
          <dt>产品数</dt>
          <dd>{itemCount}</dd>
        </div>
        {budget ? (
          <div>
            <dt>预算参考</dt>
            <dd>¥{textOf(budget)} / 年</dd>
          </div>
        ) : null}
      </dl>
    </div>
  );
}

function extractPlanItems(plan: unknown): Array<Record<string, unknown>> {
  if (!plan || typeof plan !== 'object') return [];
  const record = plan as Record<string, unknown>;
  const rawItems = record.items ?? record.plan_items ?? record.products;
  return Array.isArray(rawItems)
    ? rawItems.filter((item): item is Record<string, unknown> =>
        Boolean(item) && typeof item === 'object',
      )
    : [];
}

function textOf(value: unknown): string {
  if (value === null || value === undefined) return '';
  return typeof value === 'string' ? value : String(value);
}

function normalizeHistoryMessages(messages: ChatMessage[]): ChatMessage[] {
  return messages.map((message) => ({
    role: message.role,
    content: message.content,
    additionalInfo: normalizeAdditionalInfo(message.additional_info),
  }));
}

function isUnauthorized(reason: unknown): boolean {
  return reason instanceof ApiError && reason.status === 401;
}

function isAbortError(reason: unknown): boolean {
  return reason instanceof DOMException && reason.name === 'AbortError';
}

function formatThreadTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (num: number) => String(num).padStart(2, '0');
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}
