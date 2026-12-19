import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

import { attachInfoToLastAssistantMessage, normalizeAdditionalInfo } from '../additionalInfo';
import {
  buildDecisionSubmission,
  decisionRecovery,
  getVisiblePendingInterrupt,
  isClaimInterrupt,
  isHandoffInterrupt,
  removeTrailingEmptyAssistant,
  rollbackFailedDecision,
  shouldAcceptHistoryResult,
  withDraftEdits,
} from '../advisorState';
import {
  ApiError,
  getChatHistory,
  getInsurancePlan,
  parseInterrupt,
  renameChatThread,
  streamChat,
} from '../api';
import {
  collectPlanIds,
  isAbortError,
  isUnauthorized,
  mergePlanItemStatuses,
  normalizeHistoryMessages,
  type ProductPlanStatus,
} from '../components/advisor/advisorFormatters';
import type { SelectedSource } from '../components/advisor/CitationDrawer';
import type {
  ChatMessage,
  ChatThread,
  ClaimCreatePayload,
  HandoffTicketDraft,
  PendingInterrupt,
} from '../types';

export function useAdvisorStream(options: {
  accessToken: string;
  initialInput: string;
  onPrefillConsumed: () => void;
  onSessionExpired: () => void;
  activeThreadId: string | null;
  activeThreadIdRef: React.MutableRefObject<string | null>;
  threads: ChatThread[];
  setThreads: React.Dispatch<React.SetStateAction<ChatThread[]>>;
  loadingThreads: boolean;
  createThreadAbortRef: React.MutableRefObject<AbortController | null>;
  createThread: (onCreated?: () => void) => Promise<ChatThread | null>;
  plansDrawerOpen: boolean;
  ticketsDrawerOpen: boolean;
  loadInsurancePlans: () => Promise<boolean>;
  loadHumanTickets: () => Promise<void>;
  focusComposer: () => void;
}) {
  const {
    accessToken,
    initialInput,
    onPrefillConsumed,
    onSessionExpired,
    activeThreadId,
    activeThreadIdRef,
    threads,
    setThreads,
    loadingThreads,
    createThreadAbortRef,
    createThread,
    plansDrawerOpen,
    ticketsDrawerOpen,
    loadInsurancePlans,
    loadHumanTickets,
    focusComposer,
  } = options;

  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState(initialInput);
  useEffect(onPrefillConsumed, [onPrefillConsumed]);
  const [loadingMessages, setLoadingMessages] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingInterrupt, setPendingInterrupt] = useState<PendingInterrupt | null>(null);
  const [rejectReasonOpen, setRejectReasonOpen] = useState(false);
  const [rejectReason, setRejectReason] = useState('');
  const [selectedSource, setSelectedSource] = useState<SelectedSource | null>(null);
  const [planItemStatuses, setPlanItemStatuses] = useState<Record<string, ProductPlanStatus>>({});

  const bottomRef = useRef<HTMLDivElement | null>(null);
  const instantScrollRef = useRef(false);
  const loadingMessagesRef = useRef(false);
  const chatAbortRef = useRef<AbortController | null>(null);
  const historyAbortRef = useRef<AbortController | null>(null);
  const historySeqRef = useRef(0);

  const visiblePendingInterrupt = getVisiblePendingInterrupt(pendingInterrupt, activeThreadId);
  const visibleInterrupt = visiblePendingInterrupt?.interrupt ?? null;
  const planIdsKey = useMemo(
    () => collectPlanIds(messages, visibleInterrupt).join('|'),
    [messages, visibleInterrupt],
  );

  const stopGeneration = useCallback(() => {
    chatAbortRef.current?.abort();
    chatAbortRef.current = null;
  }, []);

  const handleStopGeneration = useCallback(() => {
    chatAbortRef.current?.abort('manual-stop');
    setSending(false);
    focusComposer();
  }, [focusComposer]);

  const abortStreamAndHistory = useCallback(() => {
    stopGeneration();
    historyAbortRef.current?.abort();
    historyAbortRef.current = null;
  }, [stopGeneration]);

  const resetChatViewState = useCallback(() => {
    historySeqRef.current += 1;
    loadingMessagesRef.current = false;
    setLoadingMessages(false);
    setSending(false);
    setPendingInterrupt(null);
    setRejectReasonOpen(false);
    setRejectReason('');
    setSelectedSource(null);
  }, []);

  const loadMessages = useCallback(
    async (threadId: string, edited?: PendingInterrupt) => {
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
        const sameDraft =
          edited?.threadId === threadId &&
          normalizedInterrupt?.draft_id &&
          edited.interrupt.draft_id === normalizedInterrupt.draft_id;
        setPendingInterrupt(
          sameDraft ? edited : normalizedInterrupt ? { threadId, interrupt: normalizedInterrupt } : null,
        );
        return true;
      } catch (reason) {
        if (isAbortError(reason) || controller.signal.aborted) return;
        if (isUnauthorized(reason)) {
          onSessionExpired();
          return;
        }
        if (requestSeq === historySeqRef.current && activeThreadIdRef.current === threadId) {
          setError(reason instanceof Error ? reason.message : '会话历史加载失败');
        }
      } finally {
        if (requestSeq === historySeqRef.current) {
          loadingMessagesRef.current = false;
          setLoadingMessages(false);
        }
      }
    },
    [accessToken, activeThreadIdRef, onSessionExpired],
  );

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
  }, [accessToken, onSessionExpired, planIdsKey]);

  const appendAssistantChunk = useCallback((chunk: string) => {
    setMessages((current) => {
      const next = [...current];
      const last = next[next.length - 1];
      if (last?.role === 'assistant') {
        next[next.length - 1] = { ...last, content: last.content + chunk };
      }
      return next;
    });
  }, []);

  const appendAdditionalInfo = useCallback((raw: unknown) => {
    const info = normalizeAdditionalInfo(raw);
    setMessages((current) => attachInfoToLastAssistantMessage(current, info));
  }, []);

  const removeEmptyAssistantMessage = useCallback(() => {
    setMessages((current) => removeTrailingEmptyAssistant(current));
  }, []);

  const sendMessage = useCallback(
    async (overrideContent?: string) => {
      if (overrideContent === undefined) {
        focusComposer();
      }
      const content = (overrideContent ?? input).trim();
      if (
        !content ||
        sending ||
        loadingThreads ||
        createThreadAbortRef.current ||
        loadingMessagesRef.current
      ) {
        return;
      }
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
          const created = await createThread(() => {
            setMessages([]);
            setPendingInterrupt(null);
          });
          if (!created || controller.signal.aborted || chatAbortRef.current !== controller) {
            if (!created && !controller.signal.aborted && overrideContent === undefined) setInput((current) => current || content);
            return;
          }
          threadId = created.id;
        }
        const existingThread = threads.find((thread) => thread.id === threadId);
        const autoTitle =
          !existingThread || existingThread.title === '保险咨询' ? content.slice(0, 20) : null;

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
        if (reason instanceof ApiError && reason.status === 503) {
          if (overrideContent === undefined) setInput((current) => current || content);
          setError(reason.message);
          return;
        }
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
    },
    [
      accessToken,
      activeThreadIdRef,
      appendAdditionalInfo,
      appendAssistantChunk,
      createThread,
      createThreadAbortRef,
      focusComposer,
      input,
      loadMessages,
      loadingThreads,
      onSessionExpired,
      removeEmptyAssistantMessage,
      sending,
      setThreads,
      threads,
    ],
  );

  const submitDecision = useCallback(
    async (
      action: 'approve' | 'reject' | 'discard',
      reason?: string,
      handoffPayload?: HandoffTicketDraft,
      claimPayload?: ClaimCreatePayload,
    ) => {
      const targetPending = getVisiblePendingInterrupt(
        pendingInterrupt,
        activeThreadIdRef.current,
      );
      if (
        !targetPending ||
        sending ||
        createThreadAbortRef.current ||
        loadingMessagesRef.current
      ) {
        return;
      }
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
        setMessages((current) =>
          rollbackFailedDecision({
            messages: current,
            pendingToRestore: edited,
            optimisticUserText: userText,
            receivedResponse,
            isStaleDraft: recovery === 'stale',
          }).messages,
        );
        if (recovery === 'restore') {
          setPendingInterrupt(edited);
        } else {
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
    },
    [
      accessToken,
      activeThreadIdRef,
      appendAdditionalInfo,
      appendAssistantChunk,
      createThreadAbortRef,
      focusComposer,
      loadHumanTickets,
      loadInsurancePlans,
      loadMessages,
      onSessionExpired,
      pendingInterrupt,
      plansDrawerOpen,
      removeEmptyAssistantMessage,
      sending,
      ticketsDrawerOpen,
    ],
  );

  return {
    messages,
    setMessages,
    input,
    setInput,
    loadingMessages,
    loadingMessagesRef,
    sending,
    error,
    setError,
    pendingInterrupt,
    setPendingInterrupt,
    visibleInterrupt,
    rejectReasonOpen,
    setRejectReasonOpen,
    rejectReason,
    setRejectReason,
    selectedSource,
    setSelectedSource,
    planItemStatuses,
    bottomRef,
    stopGeneration,
    handleStopGeneration,
    abortStreamAndHistory,
    resetChatViewState,
    loadMessages,
    sendMessage,
    submitDecision,
  };
}
