import type {
  ChatInterrupt,
  ChatMessage,
  HandoffInterrupt,
  HandoffTicketDraft,
  PendingInterrupt,
} from './types';

export type DecisionAction = 'approve' | 'reject' | 'discard';

/** 与后端 HANDOFF_CATEGORIES 保持一致，供工单确认卡片下拉选择。 */
export const HANDOFF_CATEGORIES = [
  '理赔咨询',
  '核保与健康告知',
  '退保与保单变更',
  '投诉与纠纷',
  '产品与方案咨询',
  '其他人工服务',
] as const;

export function handoffCategoryOptions(currentCategory: string): string[] {
  const trimmed = currentCategory.trim();
  const defaults: string[] = [...HANDOFF_CATEGORIES];
  if (trimmed && !defaults.includes(trimmed)) {
    return [trimmed, ...defaults];
  }
  return defaults;
}

export function isHandoffInterrupt(
  interrupt: ChatInterrupt,
): interrupt is HandoffInterrupt {
  return interrupt.interrupt_type === 'handoff_confirm' || 'ticket' in interrupt;
}

export function normalizeHandoffDraftForm(draft: HandoffTicketDraft): HandoffTicketDraft {
  const optionalText = (value: string | null | undefined) => {
    const trimmed = value?.trim() ?? '';
    return trimmed ? trimmed : null;
  };
  return {
    category: draft.category.trim(),
    reason: draft.reason.trim(),
    contact_name: draft.contact_name.trim(),
    contact_phone: draft.contact_phone.trim(),
    policy_no: optionalText(draft.policy_no),
    preferred_time: optionalText(draft.preferred_time),
  };
}

export function validateHandoffDraftForm(draft: HandoffTicketDraft): string | null {
  const normalized = normalizeHandoffDraftForm(draft);
  if (!normalized.category) return '请选择或填写咨询类型';
  if (normalized.category.length > 50) return '咨询类型不能超过 50 个字符';
  if (!normalized.contact_name) return '请填写联系姓名';
  if (normalized.contact_name.length > 100) return '联系姓名不能超过 100 个字符';
  if (!normalized.contact_phone) return '请填写联系电话';
  const digits = normalized.contact_phone.replace(/\D/g, '');
  if (
    digits.length < 6 ||
    digits.length > 20 ||
    /[^0-9+\-() ]/.test(normalized.contact_phone)
  ) {
    return '请输入有效的联系电话（6至20位数字，可含 +-() 和空格）';
  }
  if (!normalized.reason) return '请填写遇到的问题';
  if (normalized.reason.length > 2000) return '遇到的问题不能超过 2000 个字符';
  if (normalized.policy_no) {
    if (
      normalized.policy_no.length > 80 ||
      !/[a-zA-Z0-9]/.test(normalized.policy_no) ||
      /[^a-zA-Z0-9\-_/]/.test(normalized.policy_no)
    ) {
      return '保单号格式无效（仅支持字母、数字及 -_/）';
    }
  }
  if (normalized.preferred_time && normalized.preferred_time.length > 100) {
    return '方便联系时间不能超过 100 个字符';
  }
  return null;
}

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
  handoffPayload?: HandoffTicketDraft,
): {
  decision: Record<string, unknown>;
  userText: string;
} {
  const draftId = pending.interrupt.draft_id;
  const handoff = isHandoffInterrupt(pending.interrupt);
  const trimmedReason = reason?.trim() || '未填写调整方向';
  const decision: Record<string, unknown> =
    action === 'approve'
      ? {
          action: 'approve',
          ...(handoff && handoffPayload
            ? { payload: normalizeHandoffDraftForm(handoffPayload) }
            : {}),
        }
      : action === 'discard'
        ? { action: 'discard' }
        : { action: 'reject', reject_reason: trimmedReason };

  if (draftId) {
    decision.draft_id = draftId;
  }

  const userText = handoff
    ? action === 'approve'
      ? '确认提交人工服务工单'
      : '暂不提交人工服务工单'
    : action === 'approve'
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

export function parseSseErrorPayload(data: string): {
  status: number;
  message: string;
  code?: string;
} {
  let parsed: Record<string, unknown> | null = null;
  try {
    const raw = JSON.parse(data) as unknown;
    if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
      parsed = raw as Record<string, unknown>;
    }
  } catch {
    parsed = null;
  }
  const rawStatus = parsed?.status;
  const status =
    typeof rawStatus === 'number' &&
    Number.isInteger(rawStatus) &&
    rawStatus >= 400 &&
    rawStatus < 600
      ? rawStatus
      : 500;
  const rawMessage = parsed?.message;
  const message =
    typeof rawMessage === 'string' && rawMessage.trim() ? rawMessage : data;
  const rawCode = parsed?.code;
  const code =
    typeof rawCode === 'string' && rawCode.trim() ? rawCode : undefined;
  return { status, message, code };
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
