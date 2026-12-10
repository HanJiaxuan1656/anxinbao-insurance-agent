import type { AdditionalInfo, AdditionalPolicy, AdditionalProduct, ClauseSource } from './types';

const RESERVED_OBJECT_KEYS = new Set([
  'clause_sources',
  'sources',
  'plan_items',
  'candidate_products',
  'candidates_products',
  'policies',
  'policy_items',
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

function productEntryKey(product: AdditionalProduct): string | null {
  const primary = product.id ?? product.product_id;
  if (primary === undefined || primary === null || primary === '') return null;
  const planId = product.plan_id ? String(product.plan_id) : '';
  return `${String(primary)}::${planId}`;
}

function mergeProductLists(
  existing: AdditionalProduct[],
  incoming: AdditionalProduct[],
): AdditionalProduct[] {
  const merged = [...existing];
  const indexByKey = new Map<string, number>();
  merged.forEach((product, index) => {
    const key = productEntryKey(product);
    if (key) indexByKey.set(key, index);
  });

  for (const product of incoming) {
    const key = productEntryKey(product);
    if (key && indexByKey.has(key)) {
      merged[indexByKey.get(key)!] = product;
      continue;
    }
    if (key) indexByKey.set(key, merged.length);
    merged.push(product);
  }
  return merged;
}

function mergeAdditionalInfo(existing: AdditionalInfo[], incoming: AdditionalInfo[]): AdditionalInfo[] {
  const merged = [...existing];
  for (const item of incoming) {
    if (item.type === 'products') {
      const idx = merged.findIndex(
        (entry) => entry.type === 'products' && entry.title === item.title,
      );
      if (idx >= 0) {
        const current = merged[idx];
        if (current.type === 'products') {
          merged[idx] = {
            ...current,
            products: mergeProductLists(current.products, item.products),
          };
        }
        continue;
      }
    }
    merged.push(item);
  }
  return merged;
}
