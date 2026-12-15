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

export interface InsuredProfileEntry {
  key: string;
  label: string;
  value: string;
}

const PROFILE_FIELD_SPECS: ReadonlyArray<{
  keys: readonly string[];
  label: string;
  isRelation?: boolean;
}> = [
  {
    keys: ['insured_name', 'name', 'insured_for', 'relation', 'relationship', '关系', '被保人', '被保险人', '投保对象', '对象'],
    label: '被保对象',
    isRelation: true,
  },
  { keys: ['age', '年龄'], label: '年龄' },
  { keys: ['father_age', '父亲年龄', '爸爸年龄'], label: '父亲年龄' },
  { keys: ['mother_age', '母亲年龄', '妈妈年龄'], label: '母亲年龄' },
  { keys: ['gender', 'sex', '性别'], label: '性别' },
  { keys: ['occupation_class', 'occupation', 'identity', '身份', '职业'], label: '职业 / 身份' },
  { keys: ['social_insurance', 'social_security', 'existing_coverage', '已有保障', '社保'], label: '社保 / 已有保障' },
  { keys: ['health_note', '健康状况'], label: '健康状况' },
  { keys: ['annual_budget', 'annual_premium_budget', 'total_annual_budget', '年预算', '年度总预算', '总预算'], label: '年缴预算' },
  { keys: ['preference', '偏好'], label: '投保偏好' },
];

const AGE_KEYS: ReadonlySet<string> = new Set([
  'age',
  '年龄',
  'father_age',
  '父亲年龄',
  '爸爸年龄',
  'mother_age',
  '母亲年龄',
  '妈妈年龄',
]);

function isAgeKey(key: string): boolean {
  return AGE_KEYS.has(key);
}

function formatProfileValue(key: string, raw: unknown): string | null {
  if (raw === null || raw === undefined) return null;
  if (typeof raw === 'boolean') {
    if (key === 'social_security' || key === 'social_insurance') {
      return raw ? '有社保' : '无社保';
    }
    return raw ? '是' : '否';
  }
  if (typeof raw === 'number') {
    if (!Number.isFinite(raw)) return null;
    if (isAgeKey(key)) return `${raw}岁`;
    return String(raw);
  }
  if (typeof raw === 'string') {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    if (key === 'gender' || key === 'sex') {
      if (trimmed === 'male') return '男';
      if (trimmed === 'female') return '女';
    }
    if (key === 'social_security' || key === 'social_insurance') {
      if (trimmed === 'yes') return '有社保';
      if (trimmed === 'no') return '无社保';
    }
    if (key === 'occupation_class' && /^\d+(?:-\d+)?$/.test(trimmed)) return `${trimmed}类`;
    if (isAgeKey(key) && /^\d+$/.test(trimmed)) {
      return `${trimmed}岁`;
    }
    return trimmed;
  }
  return null;
}

// 旧快照的 insured_profile 是推荐时的画像。只要存在出单资料，就不混入原画像。
function issuedProfile(snapshot: Record<string, unknown> | null | undefined) {
  const answers = snapshot?.quote_answers;
  if (!answers || typeof answers !== 'object' || Array.isArray(answers)) return null;
  const profile: Record<string, unknown> = {};
  for (const key of ['age', 'gender', 'social_security', 'occupation_class']) {
    const value = (answers as Record<string, unknown>)[`insured.${key}`];
    if (value != null && value !== '') profile[key] = value;
  }
  return Object.keys(profile).length > 0 ? profile : null;
}

export function policyProfileLabel(snapshot: Record<string, unknown> | null | undefined): string {
  return issuedProfile(snapshot) ? '投保时被保险人信息' : '历史方案画像（仅供参考）';
}

function resolveRawInsuredProfile(
  policySnapshot: Record<string, unknown> | null | undefined,
): Record<string, unknown> | null {
  if (!policySnapshot || typeof policySnapshot !== 'object') return null;
  const raw = issuedProfile(policySnapshot) ?? policySnapshot.insured_profile;
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  return raw as Record<string, unknown>;
}

export function extractInsuredProfileEntries(
  policySnapshot: Record<string, unknown> | null | undefined,
): InsuredProfileEntry[] {
  const profile = resolveRawInsuredProfile(policySnapshot);
  if (!profile) return [];

  const entries: InsuredProfileEntry[] = [];
  const consumedKeys = new Set<string>();

  for (const spec of PROFILE_FIELD_SPECS) {
    for (const key of spec.keys) {
      if (!(key in profile)) continue;
      consumedKeys.add(key);
      const formatted = formatProfileValue(key, profile[key]);
      if (formatted && !entries.some((item) => item.label === spec.label)) {
        entries.push({ key, label: spec.label, value: formatted });
      }
    }
  }

  for (const [key, rawValue] of Object.entries(profile)) {
    if (consumedKeys.has(key) || key === 'holder_name') continue;
    const formatted = formatProfileValue(key, rawValue);
    if (formatted) {
      entries.push({ key, label: key, value: formatted });
    }
  }

  return entries;
}

export function formatInsuredProfileSummary(
  policySnapshot: Record<string, unknown> | null | undefined,
): string | null {
  const entries = extractInsuredProfileEntries(policySnapshot);
  if (entries.length === 0) return null;
  const relationLabels = new Set(['被保对象']);
  const toLabeledPart = (entry: InsuredProfileEntry) => `${entry.label}：${entry.value}`;
  const summaryParts = entries
    .filter((entry) => !relationLabels.has(entry.label) && entry.label !== '年缴预算' && entry.label !== '投保偏好')
    .map(toLabeledPart);
  if (summaryParts.length > 0) {
    return summaryParts.join(' · ');
  }
  return entries.map(toLabeledPart).join(' · ');
}
