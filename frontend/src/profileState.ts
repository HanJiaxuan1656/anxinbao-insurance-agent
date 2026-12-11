import type { ClaimStatus, OrderStatus, PolicyStatus } from './types';

export type ProfileTab = 'policies' | 'orders' | 'plans' | 'claims' | 'tickets';

const VALID_TABS: readonly ProfileTab[] = ['policies', 'orders', 'plans', 'claims', 'tickets'];

export function parseProfileTab(search: string): ProfileTab {
  const params = new URLSearchParams(search);
  const raw = (params.get('tab') ?? '').trim().toLowerCase();
  if (VALID_TABS.includes(raw as ProfileTab)) {
    return raw as ProfileTab;
  }
  return 'policies';
}

const POLICY_STATUS_LABELS: Record<PolicyStatus, string> = {
  pending: '待生效',
  active: '保障中',
  expired: '已到期',
  terminated: '已终止',
};

const POLICY_STATUS_COLORS: Record<PolicyStatus, string> = {
  pending: 'processing',
  active: 'success',
  expired: 'default',
  terminated: 'error',
};

export function policyStatusLabel(status: string | null | undefined): string {
  const key = (status ?? '').trim().toLowerCase() as PolicyStatus;
  return POLICY_STATUS_LABELS[key] ?? (status?.trim() || '未知状态');
}

export function policyStatusColor(status: string | null | undefined): string {
  const key = (status ?? '').trim().toLowerCase() as PolicyStatus;
  return POLICY_STATUS_COLORS[key] ?? 'default';
}

const ORDER_STATUS_LABELS: Record<OrderStatus, string> = {
  pending_payment: '待支付',
  pending_policy: '待出单',
  paid: '已支付',
  completed: '已完成',
  cancelled: '已取消',
};

const ORDER_STATUS_COLORS: Record<OrderStatus, string> = {
  pending_payment: 'warning',
  pending_policy: 'processing',
  paid: 'cyan',
  completed: 'success',
  cancelled: 'default',
};

export function orderStatusLabel(status: string | null | undefined): string {
  const key = (status ?? '').trim().toLowerCase() as OrderStatus;
  return ORDER_STATUS_LABELS[key] ?? (status?.trim() || '未知状态');
}

export function orderStatusColor(status: string | null | undefined): string {
  const key = (status ?? '').trim().toLowerCase() as OrderStatus;
  return ORDER_STATUS_COLORS[key] ?? 'default';
}

const CLAIM_STATUS_LABELS: Record<ClaimStatus, string> = {
  submitted: '已提交',
  reviewing: '审核中',
  approved: '已通过',
  rejected: '已驳回',
  paid: '已赔付',
};

const CLAIM_STATUS_COLORS: Record<ClaimStatus, string> = {
  submitted: 'blue',
  reviewing: 'processing',
  approved: 'cyan',
  rejected: 'error',
  paid: 'success',
};

export function claimStatusLabel(status: string | null | undefined): string {
  const key = (status ?? '').trim().toLowerCase() as ClaimStatus;
  return CLAIM_STATUS_LABELS[key] ?? (status?.trim() || '未知状态');
}

export function claimStatusColor(status: string | null | undefined): string {
  const key = (status ?? '').trim().toLowerCase() as ClaimStatus;
  return CLAIM_STATUS_COLORS[key] ?? 'default';
}

export function formatMoney(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  const num = typeof value === 'number' ? value : Number(value);
  if (!Number.isFinite(num)) return String(value);
  return `¥${num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function formatDateOnly(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

export function formatPaymentFrequency(value: string | null | undefined): string {
  if (!value) return '—';
  const normalized = value.trim().toLowerCase();
  if (normalized === 'annual' || normalized === 'yearly') return '年缴';
  if (normalized === 'monthly') return '月缴';
  if (normalized === 'single' || normalized === 'lump_sum') return '趸缴';
  return value;
}

export function validateClaimDraft(input: {
  policyId: string;
  amount?: string;
  description: string;
}): {
  error: string | null;
  amount: number | null;
  description: string;
} {
  const policyId = input.policyId.trim();
  const description = input.description.trim();
  const rawAmount = (input.amount ?? '').trim();

  if (!policyId) {
    return { error: '请选择需要理赔的保单', amount: null, description };
  }

  let parsedAmount: number | null = null;
  if (rawAmount) {
    if (!/^\d+(\.\d{1,2})?$/.test(rawAmount)) {
      return { error: '申请理赔金额格式无效（最多保留两位小数）', amount: null, description };
    }
    parsedAmount = Number(rawAmount);
    if (!Number.isFinite(parsedAmount) || parsedAmount < 0) {
      return { error: '申请理赔金额不能为负数', amount: null, description };
    }
  }

  if (description.length < 2) {
    return { error: '请填写至少 2 个字的理赔情况说明', amount: parsedAmount, description };
  }
  if (description.length > 1000) {
    return { error: '理赔情况说明不能超过 1000 个字符', amount: parsedAmount, description };
  }

  return { error: null, amount: parsedAmount, description };
}
