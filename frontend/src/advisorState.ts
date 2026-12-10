import type { ChatMessage, PendingInterrupt } from './types';

export type DecisionAction = 'approve' | 'reject' | 'discard';

export function getVisiblePendingInterrupt(
  pending: PendingInterrupt | null,
  activeThreadId: string | null,
): PendingInterrupt | null {
  if (!pending || !activeThreadId) return null;
  return pending.threadId === activeThreadId ? pending : null;
}

export function shouldAcceptHistoryResult(params: {
  requestSeq: number;
  currentSeq: number;
  threadId: string;
  activeThreadId: string | null;
  aborted: boolean;
}): boolean {
  return (
    !params.aborted &&
    params.requestSeq === params.currentSeq &&
    params.activeThreadId === params.threadId
  );
}

export function buildDecisionSubmission(
  action: DecisionAction,
  pending: PendingInterrupt,
  reason?: string,
): {
  decision: Record<string, unknown>;
  userText: string;
} {
  const draftId = pending.interrupt.draft_id;
  const trimmedReason = reason?.trim() || '未填写调整方向';
  const decision: Record<string, unknown> =
    action === 'approve'
      ? { action: 'approve' }
      : action === 'discard'
        ? { action: 'discard' }
        : { action: 'reject', reject_reason: trimmedReason };

  if (draftId) {
    decision.draft_id = draftId;
  }

  const userText =
    action === 'approve'
      ? '确认保存保险方案'
      : action === 'discard'
        ? '暂不生成方案'
        : `继续调整方案，调整方向：${trimmedReason}`;

  return { decision, userText };
}

export function removeTrailingEmptyAssistant(messages: ChatMessage[]): ChatMessage[] {
  const last = messages[messages.length - 1];
  if (last?.role === 'assistant' && last.content === '') {
    return messages.slice(0, -1);
  }
  return messages;
}

export function rollbackFailedDecision(params: {
  messages: ChatMessage[];
  pendingToRestore: PendingInterrupt;
  optimisticUserText: string;
  receivedResponse: boolean;
  isStaleDraft: boolean;
}): {
  messages: ChatMessage[];
  pendingInterrupt: PendingInterrupt | null;
} {
  if (params.receivedResponse) {
    return {
      messages: removeTrailingEmptyAssistant(params.messages),
      pendingInterrupt: null,
    };
  }

  const cleaned = removeTrailingEmptyAssistant(params.messages);
  const last = cleaned[cleaned.length - 1];
  const nextMessages =
    last?.role === 'user' && last.content === params.optimisticUserText
      ? cleaned.slice(0, -1)
      : cleaned;

  return {
    messages: nextMessages,
    pendingInterrupt: params.isStaleDraft ? null : params.pendingToRestore,
  };
}
