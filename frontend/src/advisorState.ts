import type {
  ChatInterrupt,
  ChatMessage,
  ClaimCreatePayload,
  ClaimDraft,
  ClaimInterrupt,
  HandoffInterrupt,
  HandoffTicketDraft,
  InsurancePlan,
  InsurancePlanStatus,
  PendingInterrupt,
} from './types';

export type DecisionAction = 'approve' | 'reject' | 'discard';

const PLAN_STATUS_LABELS: Record<InsurancePlanStatus, string> = {
  uninsured: '未投保',
  applying: '投保中',
  insured: '已投保',
};

const PLAN_STATUS_COLORS: Record<InsurancePlanStatus, string> = {
  uninsured: 'default',
  applying: 'processing',
  insured: 'success',
};

export function normalizeInsurancePlanStatus(
  status: string | null | undefined,
): InsurancePlanStatus | null {
  const normalized = (status ?? '').trim().toLowerCase();
  if (
    normalized === 'uninsured' ||
    normalized === 'applying' ||
    normalized === 'insured'
  ) {
    return normalized;
  }
  return null;
}

export function insurancePlanStatusLabel(status: string | null | undefined): string {
  const normalized = normalizeInsurancePlanStatus(status);
  return normalized ? PLAN_STATUS_LABELS[normalized] : (status?.trim() || '未知状态');
}

export function insurancePlanStatusColor(status: string | null | undefined): string {
  const normalized = normalizeInsurancePlanStatus(status);
  return normalized ? PLAN_STATUS_COLORS[normalized] : 'default';
}

export function canDeleteInsurancePlan(plan: Pick<InsurancePlan, 'status' | 'items'>): boolean {
  if (normalizeInsurancePlanStatus(plan.status) !== 'uninsured') {
    return false;
  }
  return plan.items.every((item) => normalizeInsurancePlanStatus(item.status) === 'uninsured');
}

export function getPlanDeleteDisabledReason(
  plan: Pick<InsurancePlan, 'status' | 'items'>,
): string | null {
  if (canDeleteInsurancePlan(plan)) return null;
  if (plan.items.some((item) => normalizeInsurancePlanStatus(item.status) === 'applying')) {
    return '方案中有待支付订单，不可删除。可在“我的订单”中支付或取消。';
  }
  return '已有产品投保或处于投保中，不可删除';
}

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

export function isClaimInterrupt(
  interrupt: ChatInterrupt,
): interrupt is ClaimInterrupt {
  return interrupt.interrupt_type === 'claim_confirm' || 'claim' in interrupt;
}

export interface ClaimDraftFormState {
  incident_at?: string;
  policy_id: string;
  amount: string;
  description: string;
}

export function incidentPayload(localTime: string): string | null {
  return localTime ? `${localTime}+08:00` : null;
}

function beijingInput(instant: string): string {
  const timestamp = Date.parse(instant);
  return Number.isFinite(timestamp) ? new Date(timestamp + 8 * 3600000).toISOString().slice(0, 19) : '';
}

export function normalizeClaimDraftForm(draft: ClaimDraft): ClaimDraftFormState {
  const amount =
    draft.amount === null || draft.amount === undefined
      ? ''
      : String(draft.amount).trim();
  return {
    policy_id: draft.policy_id.trim(),
    ...(draft.incident_at ? { incident_at: beijingInput(draft.incident_at) } : {}),
    amount,
    description: draft.description.trim(),
  };
}

export function validateClaimDraftForm(form: ClaimDraftFormState): {
  error: string | null;
  payload?: ClaimCreatePayload;
} {
  const policyId = form.policy_id.trim();
  const rawAmount = form.amount.trim();
  const description = form.description.trim();

  if (!policyId) {
    return { error: '请选择需要理赔的保单' };
  }

  let parsedAmount: number | null = null;
  if (rawAmount) {
    if (!/^\d+(\.\d{1,2})?$/.test(rawAmount)) {
      return { error: '申请理赔金额格式无效（最多保留两位小数）' };
    }
    parsedAmount = Number(rawAmount);
    if (!Number.isFinite(parsedAmount) || parsedAmount < 0) {
      return { error: '申请理赔金额不能为负数' };
    }
  }

  if (description.length < 2) {
    return { error: '请填写至少 2 个字的出险及理赔说明' };
  }
  if (description.length > 1000) {
    return { error: '出险及理赔说明不能超过 1000 个字符' };
  }

  return {
    error: null,
    payload: {
      policy_id: policyId,
      ...(form.incident_at !== undefined ? { incident_at: incidentPayload(form.incident_at) } : {}),
      amount: parsedAmount,
      description,
    },
  };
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
  claimPayload?: ClaimCreatePayload,
): {
  decision: Record<string, unknown>;
  userText: string;
} {
  const draftId = pending.interrupt.draft_id;
  const handoff = isHandoffInterrupt(pending.interrupt);
  const claim = isClaimInterrupt(pending.interrupt);
  const trimmedReason = reason?.trim() || '未填写调整方向';
  const decision: Record<string, unknown> =
    action === 'approve'
      ? {
          action: 'approve',
          ...(handoff && handoffPayload
            ? { payload: normalizeHandoffDraftForm(handoffPayload) }
            : {}),
          ...(claim && claimPayload ? { payload: claimPayload } : {}),
        }
      : action === 'discard'
        ? { action: 'discard' }
        : { action: 'reject', reject_reason: trimmedReason };

  if (draftId) {
    decision.draft_id = draftId;
  }

  if ('change' in pending.interrupt && pending.interrupt.change) {
    const operation = pending.interrupt.change.operation;
    const verb = operation === 'delete' ? '删除' : '修改';
    return {
      decision: { ...decision, operation },
      userText: `${action === 'approve' ? '确认' : '取消'}${verb}保险方案`,
    };
  }

  const userText = handoff
    ? action === 'approve'
      ? '确认提交人工服务工单'
      : '暂不提交人工服务工单'
    : claim
      ? action === 'approve'
        ? '确认提交理赔申请'
        : '暂不提交理赔申请'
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

export function decisionRecovery(code?: string) {
  if (code === 'CHAT_THREAD_BUSY' || code === 'INVALID_HANDOFF_PAYLOAD' || code === 'INVALID_CLAIM_PAYLOAD') {
    return 'restore';
  }
  if (code === 'STALE_INTERRUPT_DRAFT' || code === 'NO_PENDING_INTERRUPT') return 'stale';
  return 'sync';
}

export function withDraftEdits(
  pending: PendingInterrupt, handoff?: HandoffTicketDraft, claim?: ClaimCreatePayload,
): PendingInterrupt {
  const card = pending.interrupt;
  if (handoff && isHandoffInterrupt(card)) {
    return { ...pending, interrupt: { ...card, ticket: handoff } };
  }
  if (claim && isClaimInterrupt(card)) {
    return { ...pending, interrupt: { ...card, claim: { ...card.claim, ...claim } } };
  }
  return pending;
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
