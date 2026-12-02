import type { AdditionalInfo, AdditionalPolicy, AdditionalProduct, ClauseSource, HandoffTicketRead, WorkflowStage } from './types';

const RESERVED_OBJECT_KEYS = new Set([
  'clause_sources',
  'sources',
  'plan_items',
  'candidate_products',
  'candidates_products',
  'policies',
  'policy_items',
  'handoff_ticket',
  'workflow_stage',
  'workflow_stages',
]);

export function normalizeAdditionalInfo(raw: unknown): AdditionalInfo[] {
  if (!raw) return [];
  if (Array.isArray(raw)) {
    if (looksLikePolicies(raw)) return policyInfo(raw);
    return productInfo(raw, inferProductTitle(raw));
  }
  if (typeof raw !== 'object') return [];

  const record = raw as Record<string, unknown>;
  const items: AdditionalInfo[] = [];

  const wrappedSources = record.clause_sources ?? record.sources;
  if (wrappedSources) {
    items.push(...sourceInfo(wrappedSources));
  }

  if (record.plan_items) {
    items.push(...productInfo(record.plan_items, '推荐方案产品'));
  }

  const wrappedCandidates = record.candidate_products ?? record.candidates_products;
  if (wrappedCandidates) {
    items.push(...productInfo(wrappedCandidates, '候选产品'));
  }

  const wrappedPolicies = record.policies ?? record.policy_items;
  if (wrappedPolicies) {
    items.push(...policyInfo(wrappedPolicies));
  }

  if (isHandoffTicket(record.handoff_ticket)) {
    items.push({ type: 'handoff_ticket', ticket: record.handoff_ticket });
  }

  const stages = normalizeWorkflowStages(record.workflow_stages ?? record.workflow_stage);
  if (stages.length) items.push({ type: 'workflow_stages', stages });

  if (looksLikePolicy(record)) {
    items.push(...policyInfo([record]));
  } else {
    const looseSourceEntries = Object.fromEntries(
      Object.entries(record).filter(([key]) => !RESERVED_OBJECT_KEYS.has(key)),
    );
    if (Object.keys(looseSourceEntries).length > 0) {
      items.push(...sourceInfo(looseSourceEntries));
    }
  }

  return items;
}

function normalizeWorkflowStages(raw: unknown): WorkflowStage[] {
  const values = Array.isArray(raw) ? raw : [raw];
  return values.flatMap((value) => {
    if (!value || typeof value !== 'object') return [];
    const record = value as Record<string, unknown>;
    if (!['research', 'planning', 'review', 'revision', 'awaiting_confirmation', 'needs_info', 'stopped'].includes(String(record.stage))
      || !['running', 'completed', 'blocked'].includes(String(record.status))
      || typeof record.message !== 'string' || !record.message.trim()) return [];
    // Only the public progress contract reaches the UI, never other model fields.
    return [{
      stage: record.stage as WorkflowStage['stage'],
      status: record.status as WorkflowStage['status'],
      message: record.message.trim(),
    }];
  });
}

export function hasMessageContent(message: { content: string; additionalInfo?: AdditionalInfo[] }): boolean {
  return message.content !== '' || Boolean(message.additionalInfo?.length);
}

function isHandoffTicket(raw: unknown): raw is HandoffTicketRead {
  if (!raw || typeof raw !== 'object') return false;
  const ticket = raw as Record<string, unknown>;
  return ['id', 'thread_id', 'category', 'reason', 'status', 'created_at', 'updated_at']
    .every((key) => typeof ticket[key] === 'string' && (ticket[key] as string).trim().length > 0);
}

function sourceInfo(raw: unknown): AdditionalInfo[] {
  const sources = normalizeSources(raw);
  return sources.length ? [{ type: 'clause_sources', sources }] : [];
}

function productInfo(raw: unknown, title: string): AdditionalInfo[] {
  const products = normalizeProducts(raw);
  return products.length ? [{ type: 'products', title, products }] : [];
}

function policyInfo(raw: unknown): AdditionalInfo[] {
  const policies = normalizePolicies(raw);
  return policies.length ? [{ type: 'policies', title: '保单信息', policies }] : [];
}

function normalizeSources(raw: unknown): ClauseSource[] {
  const entries: Array<[string | undefined, unknown]> = Array.isArray(raw)
    ? raw.map((item) => [undefined, item])
    : Object.entries(raw as Record<string, unknown>);
  return entries
    .filter((entry): entry is [string | undefined, Record<string, unknown>] =>
      Boolean(entry[1]) && typeof entry[1] === 'object',
    )
    .map(([sourceId, item]) => ({
      ...item,
      source_id: String(item.source_id ?? sourceId ?? ''),
    }))
    .filter((item) => item.source_id);
}

function normalizeProducts(raw: unknown): AdditionalProduct[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is AdditionalProduct => Boolean(item) && typeof item === 'object');
}

function normalizePolicies(raw: unknown): AdditionalPolicy[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter((item): item is AdditionalPolicy =>
    Boolean(item) && typeof item === 'object' && looksLikePolicy(item as Record<string, unknown>),
  );
}

function looksLikePolicies(items: unknown[]): boolean {
  return items.some((item) =>
    Boolean(item) && typeof item === 'object' && looksLikePolicy(item as Record<string, unknown>),
  );
}

function looksLikePolicy(record: Record<string, unknown>): boolean {
  return Boolean(record.policy_number || record.effective_at || record.coverage_snapshot || record.policy_snapshot);
}

function inferProductTitle(items: unknown[]): string {
  const first = items.find((item) => Boolean(item) && typeof item === 'object') as
    | Record<string, unknown>
    | undefined;
  return first?.product_id ? '推荐方案产品' : '候选产品';
}

export function attachInfoToLastAssistantMessage<T extends { role: string; additionalInfo?: AdditionalInfo[] }>(
  messages: T[],
  info: AdditionalInfo[],
): T[] {
  if (info.length === 0) return messages;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index].role === 'assistant') {
      const next = [...messages];
      next[index] = {
        ...messages[index],
        additionalInfo: mergeAdditionalInfo(messages[index].additionalInfo ?? [], info),
      };
      return next;
    }
  }
  return messages;
}

function mergeAdditionalInfo(existing: AdditionalInfo[], incoming: AdditionalInfo[]): AdditionalInfo[] {
  const merged = [...existing];
  for (const item of incoming) {
    if (item.type === 'workflow_stages') {
      const idx = merged.findIndex((entry) => entry.type === 'workflow_stages');
      const current = idx >= 0 ? merged[idx] : undefined;
      if (current?.type === 'workflow_stages') {
        merged[idx] = { type: 'workflow_stages', stages: mergeWorkflowStages(current.stages, item.stages) };
        continue;
      }
    }
    if (item.type === 'handoff_ticket') {
      const idx = merged.findIndex(
        (entry) => entry.type === 'handoff_ticket' && entry.ticket.id === item.ticket.id,
      );
      if (idx >= 0) {
        merged[idx] = item;
        continue;
      }
    }
    if (item.type === 'products') {
      const idx = merged.findIndex(
        (entry) => entry.type === 'products' && entry.title === item.title,
      );
      if (idx >= 0) {
        merged[idx] = item;
        continue;
      }
    }
    merged.push(item);
  }
  return merged;
}

function mergeWorkflowStages(existing: WorkflowStage[], incoming: WorkflowStage[]): WorkflowStage[] {
  const same = (left: WorkflowStage, right: WorkflowStage) =>
    left.stage === right.stage && left.status === right.status && left.message === right.message;
  let overlap = Math.min(existing.length, incoming.length);
  while (overlap > 0
    && !incoming.slice(0, overlap).every((stage, index) => same(existing[existing.length - overlap + index], stage))) {
    overlap -= 1;
  }
  const stages = [...existing];
  for (const stage of incoming.slice(overlap)) {
    if (!stages.length || !same(stages[stages.length - 1], stage)) stages.push(stage);
  }
  return stages;
}
