import { useCallback, useEffect, useRef, useState } from 'react';

import {
  createChatThread,
  deleteChatThread,
  listChatThreadsPage,
  renameChatThread,
} from '../api';
import { isUnauthorized } from '../components/advisor/advisorFormatters';
import type { ChatThread } from '../types';

export function useAdvisorThreads(options: {
  accessToken: string;
  onSessionExpired: () => void;
}) {
  const { accessToken, onSessionExpired } = options;

  const [threads, setThreads] = useState<ChatThread[]>([]);
  const [threadPage, setThreadPage] = useState(1);
  const [threadTotal, setThreadTotal] = useState(0);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [loadingThreads, setLoadingThreads] = useState(true);
  const [creatingThread, setCreatingThread] = useState(false);
  const [renamingThread, setRenamingThread] = useState<ChatThread | null>(null);
  const [renameTitle, setRenameTitle] = useState('');

  const activeThreadIdRef = useRef<string | null>(null);
  const createThreadAbortRef = useRef<AbortController | null>(null);
  const createThreadSeqRef = useRef(0);
  const threadSelectionSeqRef = useRef(0);

  useEffect(() => {
    activeThreadIdRef.current = activeThreadId;
  }, [activeThreadId]);

  const cancelThreadCreation = useCallback(() => {
    createThreadSeqRef.current += 1;
    createThreadAbortRef.current?.abort();
    createThreadAbortRef.current = null;
    setCreatingThread(false);
  }, []);

  const createThread = useCallback(
    async (onCreated?: () => void) => {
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
        onCreated?.();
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
    },
    [accessToken],
  );

  const loadThreadPage = useCallback(
    async (
      targetPage: number,
      ignore: () => boolean,
      hooks: {
        loadMessages: (threadId: string) => Promise<boolean | undefined>;
        onThreadCreated: () => void;
        onError: (msg: string) => void;
      },
    ) => {
      const selectionSeq = threadSelectionSeqRef.current;
      setLoadingThreads(true);
      try {
        const result = await listChatThreadsPage(accessToken, {
          page: targetPage,
          page_size: 20,
        });
        if (ignore() || selectionSeq !== threadSelectionSeqRef.current) return;
        setThreadTotal(result.total);
        if (targetPage === 1 && result.items.length === 0) {
          await createThread(hooks.onThreadCreated);
          return;
        }
        setThreads(result.items);
        if (targetPage === 1 && result.items.length > 0) {
          activeThreadIdRef.current = result.items[0].id;
          setActiveThreadId(result.items[0].id);
          await hooks.loadMessages(result.items[0].id);
        }
      } catch (reason) {
        if (!ignore()) {
          if (isUnauthorized(reason)) {
            onSessionExpired();
            return;
          }
          hooks.onError(reason instanceof Error ? reason.message : '会话加载失败');
        }
      } finally {
        if (!ignore()) setLoadingThreads(false);
      }
    },
    [accessToken, createThread, onSessionExpired],
  );

  const renameSelectedThread = useCallback(
    async (onError: (msg: string) => void) => {
      if (!renamingThread) return;
      const title = renameTitle.trim();
      if (!title) return;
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
        onError(reason instanceof Error ? reason.message : '重命名会话失败');
      }
    },
    [accessToken, onSessionExpired, renameTitle, renamingThread],
  );

  const removeThread = useCallback(
    async (
      threadId: string,
      hooks: {
        abortActive: () => void;
        resetView: () => void;
        clearMessages: () => void;
        loadMessages: (threadId: string) => Promise<boolean | undefined>;
        onError: (msg: string) => void;
      },
    ) => {
      if (activeThreadId === threadId) {
        hooks.abortActive();
        hooks.resetView();
      }
      try {
        await deleteChatThread(accessToken, threadId);
        const nextThreads = threads.filter((thread) => thread.id !== threadId);
        setThreads(nextThreads);
        if (activeThreadId === threadId) {
          const nextActive = nextThreads[0];
          activeThreadIdRef.current = nextActive?.id ?? null;
          setActiveThreadId(nextActive?.id ?? null);
          hooks.clearMessages();
          if (nextActive) await hooks.loadMessages(nextActive.id);
        }
      } catch (reason) {
        if (isUnauthorized(reason)) {
          onSessionExpired();
          return;
        }
        hooks.onError(reason instanceof Error ? reason.message : '删除会话失败');
      }
    },
    [accessToken, activeThreadId, onSessionExpired, threads],
  );

  return {
    threads,
    setThreads,
    threadPage,
    setThreadPage,
    threadTotal,
    activeThreadId,
    setActiveThreadId,
    activeThreadIdRef,
    loadingThreads,
    creatingThread,
    renamingThread,
    setRenamingThread,
    renameTitle,
    setRenameTitle,
    createThreadAbortRef,
    threadSelectionSeqRef,
    cancelThreadCreation,
    createThread,
    loadThreadPage,
    renameSelectedThread,
    removeThread,
  };
}
