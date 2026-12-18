import { normalizeAdditionalInfo } from '../../additionalInfo';
import { ApiError } from '../../api';
import type { ChatInterrupt, ChatMessage, ClauseSource } from '../../types';

export interface ApplyProductTarget {
  productId: string;
  planId: string;
  itemId: string;
}

export type ProductPlanStatus = 'uninsured' | 'applying' | 'insured';

export const PRODUCT_STATUS_LABELS: Record<ProductPlanStatus, string> = {
  uninsured: '未投保',
  applying: '投保中',
  insured: '已投保',
};

export function textOf(value: unknown): string {
  if (value === null || value === undefined) return '';
  return typeof value === 'string' ? value : String(value);
}

export function productPlanStatus(value: unknown): ProductPlanStatus | null {
  const status = textOf(value).toLowerCase();
  if (status === 'uninsured' || status === 'applying' || status === 'insured') return status;
  return null;
}

export function productIdOf(record: Record<string, unknown>): string | null {
  const productId = textOf(record.product_id).trim();
  return productId || null;
}

export function planIdOf(plan: unknown): string | null {
  if (!plan || typeof plan !== 'object') return null;
  const planId = textOf((plan as Record<string, unknown>).id).trim();
  return planId || null;
}

export function extractPlanItems(plan: unknown): Array<Record<string, unknown>> {
  if (!plan || typeof plan !== 'object') return [];
  const record = plan as Record<string, unknown>;
  const rawItems = record.items ?? record.plan_items ?? record.products;
  return Array.isArray(rawItems)
    ? rawItems.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    : [];
}

function addPlanId(target: Set<string>, value: unknown) {
  const planId = textOf(value).trim();
  if (planId) target.add(planId);
}

export function collectPlanIds(messages: ChatMessage[], interrupt: ChatInterrupt | null): string[] {
  const planIds = new Set<string>();
  messages.forEach((message) => {
    (message.additionalInfo ?? []).forEach((info) => {
      if (info.type !== 'products') return;
      info.products.forEach((product) => addPlanId(planIds, product.plan_id));
    });
  });
  if (interrupt && 'plan' in interrupt) {
    addPlanId(planIds, planIdOf(interrupt.plan));
    extractPlanItems(interrupt.plan).forEach((item) => addPlanId(planIds, item.plan_id));
  }
  return Array.from(planIds).sort();
}

export function mergePlanItemStatuses(plans: unknown[]): Record<string, ProductPlanStatus> {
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

export function normalizeHistoryMessages(messages: ChatMessage[]): ChatMessage[] {
  return messages.map((message) => ({
    role: message.role,
    content: message.content,
    additionalInfo: normalizeAdditionalInfo(message.additional_info),
  }));
}

export function isUnauthorized(reason: unknown): boolean {
  return reason instanceof ApiError && reason.status === 401;
}

export function isAbortError(reason: unknown): boolean {
  return reason instanceof DOMException && reason.name === 'AbortError';
}

export function formatThreadTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (num: number) => String(num).padStart(2, '0');
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function documentName(source: ClauseSource): string {
  return source.clause_name || source.document_name || source.source_id;
}

export function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}
