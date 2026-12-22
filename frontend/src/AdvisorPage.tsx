import {
  ArrowLeftOutlined,
  AuditOutlined,
  CustomerServiceOutlined,
  FileProtectOutlined,
  SafetyCertificateOutlined,
  SendOutlined,
  StopOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { Alert, Button, Input, Spin } from 'antd';
import { useCallback, useEffect, useRef, type ComponentRef } from 'react';

import {
  isUnauthorized,
  type ApplyProductTarget,
} from './components/advisor/advisorFormatters';
import { CitationDrawer } from './components/advisor/CitationDrawer';
import { InterruptCardPanel } from './components/advisor/InterruptCardPanel';
import { MessageContent } from './components/advisor/MessageList';
import { PlansDrawer } from './components/advisor/PlansDrawer';
import { ThreadSidebar } from './components/advisor/ThreadSidebar';
import { TicketsDrawer } from './components/advisor/TicketsDrawer';
import { useAdvisorDrawers, type AdvisorDrawerType } from './hooks/useAdvisorDrawers';
import { useAdvisorStream } from './hooks/useAdvisorStream';
import { useAdvisorThreads } from './hooks/useAdvisorThreads';
import type { AuthSession } from './types';

interface AdvisorPageProps {
  initialInput: string;
  onPrefillConsumed: () => void;
  initialDrawer?: AdvisorDrawerType | null;
  onConsumeDrawerQuery?: () => void;
  session: AuthSession;
  onBack: () => void;
  onGoProfile: () => void;
  onSessionExpired: () => void;
  onApplyProduct: (target: ApplyProductTarget) => void;
}

export function AdvisorPage({
  initialInput,
  onPrefillConsumed,
  initialDrawer,
  onConsumeDrawerQuery,
  session,
  onBack,
  onGoProfile,
  onSessionExpired,
  onApplyProduct,
}: AdvisorPageProps) {
  const accessToken = session.accessToken;
  const composerRef = useRef<ComponentRef<typeof Input.TextArea> | null>(null);
  const focusComposer = useCallback(() => {
    composerRef.current?.focus({ preventScroll: true });
  }, []);

  const drawers = useAdvisorDrawers(accessToken, onSessionExpired, {
    initialDrawer,
    onConsumeDrawerQuery,
  });
  const threadState = useAdvisorThreads({ accessToken, onSessionExpired });

  const stream = useAdvisorStream({
    accessToken,
    initialInput,
    onPrefillConsumed,
    onSessionExpired,
    activeThreadId: threadState.activeThreadId,
    activeThreadIdRef: threadState.activeThreadIdRef,
    threads: threadState.threads,
    setThreads: threadState.setThreads,
    loadingThreads: threadState.loadingThreads,
    createThreadAbortRef: threadState.createThreadAbortRef,
    createThread: threadState.createThread,
    plansDrawerOpen: drawers.plansDrawerOpen,
    ticketsDrawerOpen: drawers.ticketsDrawerOpen,
    loadInsurancePlans: drawers.loadInsurancePlans,
    loadHumanTickets: drawers.loadHumanTickets,
    focusComposer,
  });

  const { abortStreamAndHistory } = stream;
  const { cancelThreadCreation } = threadState;
  const { abortDrawers } = drawers;

  const abortAllRequests = useCallback(() => {
    abortStreamAndHistory();
    cancelThreadCreation();
    abortDrawers();
  }, [abortDrawers, abortStreamAndHistory, cancelThreadCreation]);

  useEffect(() => abortAllRequests, [abortAllRequests]);

  const { loadThreadPage } = threadState;
  const { loadMessages, setError, setMessages, setPendingInterrupt } = stream;

  useEffect(() => {
    let ignore = false;
    setError(null);
    void loadThreadPage(1, () => ignore, {
      loadMessages,
      onThreadCreated: () => {
        setMessages([]);
        setPendingInterrupt(null);
      },
      onError: setError,
    });
    return () => {
      ignore = true;
    };
  }, [loadMessages, loadThreadPage, setError, setMessages, setPendingInterrupt]);

  const openThread = useCallback(
    async (threadId: string) => {
      threadState.threadSelectionSeqRef.current += 1;
      threadState.cancelThreadCreation();
      if (threadState.activeThreadIdRef.current === threadId && !stream.loadingMessagesRef.current) {
        focusComposer();
        return;
      }
      stream.abortStreamAndHistory();
      stream.resetChatViewState();
      threadState.activeThreadIdRef.current = threadId;
      threadState.setActiveThreadId(threadId);
      stream.setMessages([]);
      focusComposer();
      await stream.loadMessages(threadId);
    },
    [focusComposer, stream, threadState],
  );

  async function startNewThread() {
    threadState.threadSelectionSeqRef.current += 1;
    stream.abortStreamAndHistory();
    stream.resetChatViewState();
    stream.setError(null);
    focusComposer();
    try {
      await threadState.createThread(() => {
        stream.setMessages([]);
        stream.setPendingInterrupt(null);
      });
    } catch (reason) {
      if (isUnauthorized(reason)) {
        onSessionExpired();
        return;
      }
      if (reason instanceof Error) {
        stream.setError(reason.message || '新建会话失败');
      } else {
        stream.setError('新建会话失败');
      }
    }
  }

  function changeThreadPage(nextPage: number) {
    threadState.threadSelectionSeqRef.current += 1;
    threadState.setThreadPage(nextPage);
    stream.setError(null);
    void threadState.loadThreadPage(nextPage, () => false, {
      loadMessages: stream.loadMessages,
      onThreadCreated: () => {
        stream.setMessages([]);
        stream.setPendingInterrupt(null);
      },
      onError: stream.setError,
    });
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
          <Button icon={<FileProtectOutlined />} onClick={drawers.openPlansDrawer}>
            我的方案
          </Button>
          <Button icon={<AuditOutlined />} onClick={drawers.openTicketsDrawer}>
            人工工单
          </Button>
          <Button icon={<UserOutlined />} onClick={onGoProfile}>
            个人中心
          </Button>
          <Button icon={<ArrowLeftOutlined />} onClick={onBack}>
            返回商城
          </Button>
        </div>
      </header>

      <main className="advisor-workspace">
        <ThreadSidebar
          threads={threadState.threads}
          activeThreadId={threadState.activeThreadId}
          loadingThreads={threadState.loadingThreads}
          threadPage={threadState.threadPage}
          threadTotal={threadState.threadTotal}
          renamingThread={threadState.renamingThread}
          renameTitle={threadState.renameTitle}
          onNewThread={() => void startNewThread()}
          onOpenThread={(id) => void openThread(id)}
          onStartRename={(thread) => {
            threadState.setRenamingThread(thread);
            threadState.setRenameTitle(thread.title);
          }}
          onChangeRenameTitle={threadState.setRenameTitle}
          onConfirmRename={() => {
            stream.setError(null);
            void threadState.renameSelectedThread(stream.setError);
          }}
          onCancelRename={() => {
            threadState.setRenamingThread(null);
            threadState.setRenameTitle('');
          }}
          onDeleteThread={(id) => {
            stream.setError(null);
            void threadState.removeThread(id, {
              abortActive: abortAllRequests,
              resetView: stream.resetChatViewState,
              clearMessages: () => {
                stream.setMessages([]);
                stream.setPendingInterrupt(null);
              },
              loadMessages: stream.loadMessages,
              onError: stream.setError,
            });
          }}
          onChangePage={changeThreadPage}
        />

        <section className="chat-panel">
          {stream.error ? (
            <Alert
              className="chat-alert"
              type="error"
              showIcon
              message={stream.error}
              action={
                threadState.activeThreadId ? (
                  <Button
                    size="small"
                    disabled={stream.sending || stream.loadingMessages}
                    onClick={() => void stream.loadMessages(threadState.activeThreadId!)}
                  >
                    同步会话
                  </Button>
                ) : null
              }
            />
          ) : null}
          <div className="chat-scroll">
            {stream.loadingMessages ? (
              <div className="chat-loading"><Spin /></div>
            ) : stream.messages.length === 0 ? (
              <div className="chat-empty">
                <CustomerServiceOutlined />
                <h1>你好，我是安心保智能顾问</h1>
                <p>告诉我你的年龄、职业、预算和关注的保障类型，我会协助你梳理保险方案。</p>
              </div>
            ) : (
              stream.messages.map((message, index) => (
                <div className={`chat-message chat-message--${message.role}`} key={`${message.role}-${index}`}>
                  <div>
                    {message.content ? (
                      <MessageContent
                        message={message}
                        onSourceClick={(source, answerContent) =>
                          stream.setSelectedSource({ source, answerContent })
                        }
                      />
                    ) : (
                      '正在整理回复...'
                    )}
                  </div>
                </div>
              ))
            )}
            {stream.visibleInterrupt && !stream.loadingMessages ? (
              <InterruptCardPanel
                interrupt={stream.visibleInterrupt}
                accessToken={accessToken}
                sending={stream.sending}
                planItemStatuses={stream.planItemStatuses}
                rejectReasonOpen={stream.rejectReasonOpen}
                rejectReason={stream.rejectReason}
                onChangeRejectReasonOpen={stream.setRejectReasonOpen}
                onChangeRejectReason={stream.setRejectReason}
                onSubmitDecision={(action, reason, handoffPayload, claimPayload) =>
                  void stream.submitDecision(action, reason, handoffPayload, claimPayload)
                }
                onSessionExpired={onSessionExpired}
                onApplyProduct={onApplyProduct}
              />
            ) : null}
            <div ref={stream.bottomRef} />
          </div>
          <div className="chat-composer">
            {/* 不在发送或加载时禁用输入框，避免浏览器强制失焦导致用户无法连续提问 */}
            <Input.TextArea
              ref={composerRef}
              value={stream.input}
              autoFocus
              autoSize={{ minRows: 1, maxRows: 4 }}
              placeholder="描述你的保险需求，例如：30岁，有医保，预算每年3000元，想配置医疗险和重疾险"
              onChange={(event) => stream.setInput(event.target.value)}
              onPressEnter={(event) => {
                if (!event.shiftKey) {
                  event.preventDefault();
                  void stream.sendMessage();
                }
              }}
            />
            {stream.sending ? (
              <Button danger icon={<StopOutlined />} onClick={stream.handleStopGeneration}>
                停止
              </Button>
            ) : (
              <Button
                type="primary"
                icon={<SendOutlined />}
                disabled={
                  threadState.loadingThreads ||
                  threadState.creatingThread ||
                  stream.loadingMessages
                }
                onClick={() => void stream.sendMessage()}
              >
                发送
              </Button>
            )}
          </div>
        </section>
      </main>

      <CitationDrawer
        selectedSource={stream.selectedSource}
        onClose={() => stream.setSelectedSource(null)}
      />
      <TicketsDrawer
        open={drawers.ticketsDrawerOpen}
        loading={drawers.loadingTickets}
        error={drawers.ticketsError}
        tickets={drawers.tickets}
        onClose={() => drawers.setTicketsDrawerOpen(false)}
        onRefresh={() => void drawers.loadHumanTickets()}
      />
      <PlansDrawer
        open={drawers.plansDrawerOpen}
        loading={drawers.loadingPlans}
        error={drawers.plansError}
        plans={drawers.plans}
        deletingPlanId={drawers.deletingPlanId}
        onClose={() => drawers.setPlansDrawerOpen(false)}
        onRefresh={() => void drawers.loadInsurancePlans()}
        onDeletePlan={(id) => void drawers.handleDeletePlan(id)}
        onApplyProduct={onApplyProduct}
      />
    </div>
  );
}
