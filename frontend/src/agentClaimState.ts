import type { AgentClaim, ClaimStatus } from './types';

export const AGENT_CLAIM_STATUS_OPTIONS: ReadonlyArray<{
  value: ClaimStatus;
  label: string;
  color: string;
}> = [
  { value: 'submitted', label: '已提交', color: 'blue' },
  { value: 'reviewing', label: '审核中', color: 'processing' },
  { value: 'approved', label: '已通过', color: 'cyan' },
  { value: 'rejected', label: '已驳回', color: 'error' },
  { value: 'paid', label: '已赔付', color: 'success' },
];

const STATUS_SET = new Set<string>(AGENT_CLAIM_STATUS_OPTIONS.map((item) => item.value));

const ALLOWED_TRANSITIONS: Record<ClaimStatus, readonly ClaimStatus[]> = {
  submitted: ['submitted', 'reviewing', 'approved', 'rejected'],
  reviewing: ['reviewing', 'approved', 'rejected'],
  approved: ['approved', 'reviewing', 'paid'],
  rejected: ['rejected', 'reviewing'],
  paid: [],
};

export function isAgentClaimStatus(value: string): value is ClaimStatus {
  return STATUS_SET.has(value);
}

export function getAllowedClaimNextStatuses(currentStatus: string): ClaimStatus[] {
  const normalized = currentStatus.trim().toLowerCase();
  if (!isAgentClaimStatus(normalized)) return [];
  return [...ALLOWED_TRANSITIONS[normalized]];
}

export function filterAgentClaims(claims: AgentClaim[], statusFilter: string): AgentClaim[] {
  if (!statusFilter || statusFilter === 'all') return claims;
  return claims.filter((claim) => claim.status === statusFilter);
}

export function validateAgentClaimUpdate(params: {
  currentStatus: string;
  nextStatus: string;
  amountInput: string;
  reviewNote: string;
  approvedAmount?: string | number | null;
}): {
  error: string | null;
  amount?: number | null;
  reviewNote?: string | null;
} {
  const current = params.currentStatus.trim().toLowerCase();
  const next = params.nextStatus.trim().toLowerCase();
  if (!isAgentClaimStatus(next)) {
    return { error: '请选择有效的审核状态' };
  }
  if (current === 'paid') {
    return { error: '已赔付案件为终态，不可再修改状态' };
  }
  const allowed = getAllowedClaimNextStatuses(current);
  if (!allowed.includes(next)) {
    return { error: '当前状态不支持变更为所选目标状态' };
  }

  const rawAmount = params.amountInput.trim();
  let parsedAmount: number | null = null;
  if (rawAmount) {
    if (!/^\d+(\.\d{1,2})?$/.test(rawAmount)) {
      return { error: '核定金额格式无效（最多保留两位小数）' };
    }
    parsedAmount = Number(rawAmount);
    if (!Number.isFinite(parsedAmount) || parsedAmount < 0) {
      return { error: '核定金额不能为负数' };
    }
  }

  if (next === 'approved' && parsedAmount === null) {
    return { error: '审核通过或完成赔付时，请填写核定赔付金额' };
  }
  if (next === 'paid') {
    const approved = params.approvedAmount;
    if (approved == null || approved === '' || !Number.isFinite(Number(approved))) {
      return { error: '缺少核定金额，请先重新审核' };
    }
    if (parsedAmount !== null && parsedAmount !== Number(approved)) {
      return { error: '赔付金额必须与已核定金额一致，请先重新审核' };
    }
    parsedAmount = Number(approved);
  } else if (next !== 'approved') {
    parsedAmount = null;
  }

  const trimmedNote = params.reviewNote.trim();
  if (next === 'rejected' && !trimmedNote) {
    return { error: '驳回理赔申请时必须填写审核说明/驳回原因' };
  }
  if (trimmedNote.length > 2000) {
    return { error: '审核说明不能超过 2000 个字符' };
  }

  return {
    error: null,
    amount: parsedAmount,
    reviewNote: trimmedNote || null,
  };
}
