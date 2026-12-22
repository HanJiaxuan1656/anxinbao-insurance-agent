import { readChatEvents } from './chatStream';
import { parseSseErrorPayload } from './advisorState';
import {
  normalizeAuthSession,
  normalizeUserSummary,
  type BackendAuthPayload,
  type BackendUserPayload,
} from './auth';
import type {
  AgentAuditLogRecord,
  AgentClaim,
  AgentClaimUpdatePayload,
  AgentTicket,
  AgentTicketUpdatePayload,
  AuthSession,
  ChatHistory,
  ChatInterrupt,
  ChatThread,
  ClaimCreatePayload,
  ClaimDraft,
  ClaimRecord,
  HandoffTicketDraft,
  HumanTicket,
  InsuranceCategory,
  InsurancePlan,
  InterruptAction,
  LoginType,
  OrderCreatePayload,
  OrderPaymentResult,
  OrderRecord,
  PlanInterrupt,
  PageResult,
  PaginationParams,
  PolicyRecord,
  PremiumQuote,
  PricingSchema,
  Product,
  ProfileAssetsSummary,
  UserSummary,
} from './types';

export const API_BASE = '/api/v1';

export const DEFAULT_PAGE_SIZE = 20;

export function paginationQuery(pagination: PaginationParams): string {
  const params = new URLSearchParams();
  params.set('page', String(pagination.page));
  params.set('page_size', String(pagination.page_size));
  return params.toString();
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

function extractErrorMessage(payload: unknown, fallback: string): string {
  if (!payload || typeof payload !== 'object') return fallback;
  const record = payload as Record<string, unknown>;
  if (typeof record.message === 'string' && record.message.trim()) {
    return record.message;
  }
  if (typeof record.detail === 'string' && record.detail.trim()) {
    return record.detail;
  }
  if (Array.isArray(record.detail) && record.detail.length > 0) {
    const first = record.detail[0] as Record<string, unknown> | undefined;
    if (first && typeof first.msg === 'string' && first.msg.trim()) {
      return first.msg.replace(/^Value error,\s*/i, '');
    }
  }
  return fallback;
}

function extractErrorCode(payload: unknown): string | undefined {
  if (!payload || typeof payload !== 'object') return undefined;
  const record = payload as Record<string, unknown>;
  return typeof record.code === 'string' && record.code.trim() ? record.code : undefined;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      ...init?.headers,
    },
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new ApiError(
      extractErrorMessage(error, '请求失败，请稍后重试'),
      response.status,
      extractErrorCode(error),
    );
  }
  return response.json() as Promise<T>;
}

async function authorizedRequest<T>(
  path: string,
  accessToken: string,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${accessToken}`,
      ...init?.headers,
    },
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new ApiError(
      extractErrorMessage(error, '请求失败，请稍后重试'),
      response.status,
      extractErrorCode(error),
    );
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return response.json() as Promise<T>;
}

export async function login(input: { account: string; password: string; login_type?: LoginType }): Promise<AuthSession> {
  const data = await request<BackendAuthPayload>('/auth/login', {
    method: 'POST',
    body: JSON.stringify({ ...input, login_type: input.login_type ?? 'auto' }),
  });
  return normalizeAuthSession(data);
}

export async function register(input: {
  username: string;
  email: string;
  password: string;
  displayName?: string;
}): Promise<AuthSession> {
  const data = await request<BackendAuthPayload>('/auth/register', {
    method: 'POST',
    body: JSON.stringify({
      username: input.username,
      email: input.email,
      password: input.password,
      display_name: input.displayName?.trim() || undefined,
    }),
  });
  return normalizeAuthSession(data);
}

export async function getCurrentUser(
  accessToken: string,
  signal?: AbortSignal,
): Promise<UserSummary> {
  const data = await authorizedRequest<BackendUserPayload>('/auth/me', accessToken, { signal });
  return normalizeUserSummary(data);
}

export async function logout(accessToken: string): Promise<void> {
  await authorizedRequest<void>('/auth/logout', accessToken, { method: 'POST' });
}

export function getProduct(productId: string, signal?: AbortSignal): Promise<Product> {
  return request<Product>('/products/' + encodeURIComponent(productId), { signal });
}

export function listProducts(
  category: InsuranceCategory | 'all',
  signal?: AbortSignal,
): Promise<Product[]> {
  const params = new URLSearchParams();
  if (category !== 'all') {
    params.set('category', category);
  }
  const query = params.toString();
  return request<Product[]>(`/products${query ? `?${query}` : ''}`, { signal });
}

export function listInsurancePlans(
  accessToken: string,
  signal?: AbortSignal,
): Promise<InsurancePlan[]> {
  return authorizedRequest<InsurancePlan[]>('/insurance-plans', accessToken, { signal });
}

export function getInsurancePlan(
  accessToken: string,
  planId: string,
  signal?: AbortSignal,
): Promise<InsurancePlan> {
  return authorizedRequest<InsurancePlan>(
    `/insurance-plans/${encodeURIComponent(planId)}`,
    accessToken,
    { signal },
  );
}

export async function deleteInsurancePlan(
  accessToken: string,
  planId: string,
): Promise<void> {
  await authorizedRequest<void>(
    `/insurance-plans/${encodeURIComponent(planId)}`,
    accessToken,
    { method: 'DELETE' },
  );
}

export function listPolicies(
  accessToken: string,
  signal?: AbortSignal,
): Promise<PolicyRecord[]> {
  return authorizedRequest<PolicyRecord[]>('/policies', accessToken, { signal });
}

export function getPolicy(
  accessToken: string,
  policyId: string,
  signal?: AbortSignal,
): Promise<PolicyRecord> {
  return authorizedRequest<PolicyRecord>(
    `/policies/${encodeURIComponent(policyId)}`,
    accessToken,
    { signal },
  );
}

export function listOrders(
  accessToken: string,
  signal?: AbortSignal,
): Promise<OrderRecord[]> {
  return authorizedRequest<OrderRecord[]>('/orders', accessToken, { signal });
}

export function getOrder(
  accessToken: string,
  orderId: string,
  signal?: AbortSignal,
): Promise<OrderRecord> {
  return authorizedRequest<OrderRecord>(
    `/orders/${encodeURIComponent(orderId)}`,
    accessToken,
    { signal },
  );
}

export function createOrder(
  accessToken: string,
  payload: OrderCreatePayload,
): Promise<OrderRecord> {
  return authorizedRequest<OrderRecord>('/orders', accessToken, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function payOrder(
  accessToken: string,
  orderId: string,
): Promise<OrderPaymentResult> {
  return authorizedRequest<OrderPaymentResult>(
    `/orders/${encodeURIComponent(orderId)}/pay`,
    accessToken,
    { method: 'POST' },
  );
}

export function cancelOrder(
  accessToken: string,
  orderId: string,
): Promise<OrderRecord> {
  return authorizedRequest<OrderRecord>(
    `/orders/${encodeURIComponent(orderId)}/cancel`,
    accessToken,
    { method: 'POST' },
  );
}

export function listClaims(
  accessToken: string,
  signal?: AbortSignal,
): Promise<ClaimRecord[]> {
  return authorizedRequest<ClaimRecord[]>('/claims', accessToken, { signal });
}

export function getClaim(
  accessToken: string,
  claimId: string,
  signal?: AbortSignal,
): Promise<ClaimRecord> {
  return authorizedRequest<ClaimRecord>(
    `/claims/${encodeURIComponent(claimId)}`,
    accessToken,
    { signal },
  );
}

export function createClaim(
  accessToken: string,
  payload: ClaimCreatePayload & { client_request_id: string },
): Promise<ClaimRecord> {
  return authorizedRequest<ClaimRecord>('/claims', accessToken, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function listChatThreads(accessToken: string): Promise<ChatThread[]> {
  return authorizedRequest<ChatThread[]>('/chat-threads', accessToken);
}

export function createChatThread(accessToken: string, title = '保险咨询', signal?: AbortSignal): Promise<ChatThread> {
  return authorizedRequest<ChatThread>('/chat-threads', accessToken, {
    method: 'POST',
    body: JSON.stringify({ title }),
    signal,
  });
}

export function getChatHistory(
  accessToken: string,
  threadId: string,
  signal?: AbortSignal,
): Promise<ChatHistory> {
  return authorizedRequest<ChatHistory>(`/chat-threads/${threadId}/messages`, accessToken, {
    signal,
  });
}

export function renameChatThread(
  accessToken: string,
  threadId: string,
  title: string,
): Promise<ChatThread> {
  return authorizedRequest<ChatThread>(`/chat-threads/${threadId}`, accessToken, {
    method: 'PATCH',
    body: JSON.stringify({ title }),
  });
}

export async function deleteChatThread(accessToken: string, threadId: string): Promise<void> {
  await authorizedRequest<void>(`/chat-threads/${threadId}`, accessToken, {
    method: 'DELETE',
  });
}

export function listHumanTickets(
  accessToken: string,
  signal?: AbortSignal,
): Promise<HumanTicket[]> {
  return authorizedRequest<HumanTicket[]>('/human-tickets', accessToken, { signal });
}

export function getHumanTicket(
  accessToken: string,
  ticketId: string,
  signal?: AbortSignal,
): Promise<HumanTicket> {
  return authorizedRequest<HumanTicket>(
    `/human-tickets/${encodeURIComponent(ticketId)}`,
    accessToken,
    { signal },
  );
}

export async function streamChat(
  accessToken: string,
  threadId: string,
  input: { message?: string; decision?: Record<string, unknown> },
  handlers: {
    onMessage: (chunk: string) => void;
    onReplace?: (text: string) => void;
    onAdditionalInfo?: (info: unknown) => void;
    onInterrupt?: (interrupt: ChatInterrupt) => void;
  },
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(`${API_BASE}/chat`, {
    method: 'POST',
    signal,
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${accessToken}`,
    },
    body: JSON.stringify({ thread_id: threadId, ...input }),
  });
  if (!response.ok || !response.body) {
    const error = await response.json().catch(() => null);
    throw new ApiError(
      extractErrorMessage(error, '消息发送失败，请稍后重试'),
      response.status,
      extractErrorCode(error),
    );
  }

  await readChatEvents(response.body, (event, data) => {
    if (event === 'message') handlers.onMessage(parseSseMessage(data));
    if (event === 'replace') handlers.onReplace?.(parseSseMessage(data));
    if (event === 'interrupt') {
      const interrupt = parseInterrupt(data);
      if (interrupt) handlers.onInterrupt?.(interrupt);
    }
    if (event === 'additional_info') handlers.onAdditionalInfo?.(parseJsonLike(data) ?? data);
    if (event === 'error') {
      const error = parseSseErrorPayload(data);
      throw new ApiError(error.message, error.status, error.code);
    }
  });
}

function parseSseMessage(data: string): string {
  try {
    const value = JSON.parse(data) as unknown;
    return typeof value === 'string' ? value : JSON.stringify(value);
  } catch {
    return data;
  }
}

export function parseInterrupt(raw: unknown): ChatInterrupt | null {
  const parsed = typeof raw === 'string' ? parseJsonLike(raw) : raw;
  const value = Array.isArray(parsed) ? parsed[0] : parsed;
  if (!value || typeof value !== 'object') return null;
  const candidate = value as Record<string, unknown>;
  if (typeof candidate.confirm_info !== 'string') return null;

  const draftId =
    typeof candidate.draft_id === 'string' && candidate.draft_id.trim()
      ? candidate.draft_id.trim()
      : null;
  const actions: InterruptAction[] = Array.isArray(candidate.action)
    ? candidate.action.filter(
        (item): item is InterruptAction =>
          item === 'approve' || item === 'reject' || item === 'discard',
      )
    : ['approve', 'reject', 'discard'];

  if (
    candidate.interrupt_type === 'handoff_confirm' ||
    (candidate.ticket && typeof candidate.ticket === 'object')
  ) {
    const rawTicket =
      candidate.ticket && typeof candidate.ticket === 'object'
        ? (candidate.ticket as Record<string, unknown>)
        : {};
    const ticket: HandoffTicketDraft = {
      category: typeof rawTicket.category === 'string' ? rawTicket.category : '其他人工服务',
      reason: typeof rawTicket.reason === 'string' ? rawTicket.reason : '',
      contact_name: typeof rawTicket.contact_name === 'string' ? rawTicket.contact_name : '',
      contact_phone: typeof rawTicket.contact_phone === 'string' ? rawTicket.contact_phone : '',
      policy_no: typeof rawTicket.policy_no === 'string' ? rawTicket.policy_no : null,
      preferred_time:
        typeof rawTicket.preferred_time === 'string' ? rawTicket.preferred_time : null,
    };
    return {
      interrupt_type: 'handoff_confirm',
      draft_id: draftId,
      ticket,
      confirm_info: candidate.confirm_info,
      action: actions,
    };
  }

  if (
    candidate.interrupt_type === 'claim_confirm' ||
    (candidate.claim && typeof candidate.claim === 'object')
  ) {
    const rawClaim =
      candidate.claim && typeof candidate.claim === 'object'
        ? (candidate.claim as Record<string, unknown>)
        : {};
    const rawAmount = rawClaim.amount;
    const amount =
      typeof rawAmount === 'number' || typeof rawAmount === 'string'
        ? rawAmount
        : null;
    const claim: ClaimDraft = {
      incident_at: typeof rawClaim.incident_at === 'string' ? rawClaim.incident_at : null,
      policy_id: typeof rawClaim.policy_id === 'string' ? rawClaim.policy_id : '',
      amount,
      description: typeof rawClaim.description === 'string' ? rawClaim.description : '',
      policy_number:
        typeof rawClaim.policy_number === 'string' ? rawClaim.policy_number : null,
      product_name:
        typeof rawClaim.product_name === 'string' ? rawClaim.product_name : null,
      insurer: typeof rawClaim.insurer === 'string' ? rawClaim.insurer : null,
      claim_type: typeof rawClaim.claim_type === 'string' ? rawClaim.claim_type : null,
    };
    return {
      interrupt_type: 'claim_confirm',
      draft_id: draftId,
      claim,
      confirm_info: candidate.confirm_info,
      action: actions,
    };
  }

  if (!('plan' in candidate)) return null;
  return {
    interrupt_type: 'plan_confirm',
    draft_id: draftId,
    plan: candidate.plan,
    change: candidate.change as PlanInterrupt['change'],
    confirm_info: candidate.confirm_info,
    action: actions,
  };
}

function parseJsonLike(data: string): unknown {
  try {
    return JSON.parse(data);
  } catch {
    return null;
  }
}

const AGENT_KEY_SESSION = 'insurance-agent-ticket-key';

export function readAgentKey(): string {
  return sessionStorage.getItem(AGENT_KEY_SESSION) ?? '';
}

export function saveAgentKey(key: string): void {
  sessionStorage.setItem(AGENT_KEY_SESSION, key);
}

export function clearAgentKey(): void {
  sessionStorage.removeItem(AGENT_KEY_SESSION);
}

export type AgentAuthCredential =
  | string
  | {
      accessToken?: string | null;
      agentKey?: string | null;
    };

async function agentRequest<T>(
  path: string,
  auth: AgentAuthCredential,
  init?: RequestInit,
): Promise<T> {
  const authHeaders: Record<string, string> = {};
  if (typeof auth === 'string') {
    if (auth) authHeaders['X-Agent-Key'] = auth;
  } else if (auth.agentKey?.trim()) {
    authHeaders['X-Agent-Key'] = auth.agentKey.trim();
  } else if (auth.accessToken?.trim()) {
    authHeaders.Authorization = `Bearer ${auth.accessToken.trim()}`;
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      ...authHeaders,
      ...init?.headers,
    },
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new ApiError(
      extractErrorMessage(error, '客服请求失败，请稍后重试'),
      response.status,
      extractErrorCode(error),
    );
  }
  return response.json() as Promise<T>;
}

export function listAgentTickets(
  key: AgentAuthCredential,
  status?: string,
  signal?: AbortSignal,
): Promise<AgentTicket[]> {
  const query = status && status !== 'all' ? `?status=${encodeURIComponent(status)}` : '';
  return agentRequest<AgentTicket[]>(`/agent/human-tickets${query}`, key, { signal });
}

export function updateAgentTicket(
  key: AgentAuthCredential,
  ticketId: string,
  payload: AgentTicketUpdatePayload,
): Promise<AgentTicket> {
  return agentRequest<AgentTicket>(
    `/agent/human-tickets/${encodeURIComponent(ticketId)}`,
    key,
    { method: 'PATCH', body: JSON.stringify(payload) },
  );
}

export function listAgentClaims(
  key: AgentAuthCredential,
  status?: string,
  signal?: AbortSignal,
): Promise<AgentClaim[]> {
  const query = status && status !== 'all' ? `?status=${encodeURIComponent(status)}` : '';
  return agentRequest<AgentClaim[]>(`/agent/claims${query}`, key, { signal });
}

export function updateAgentClaim(
  key: AgentAuthCredential,
  claimId: string,
  payload: AgentClaimUpdatePayload,
): Promise<AgentClaim> {
  return agentRequest<AgentClaim>(
    `/agent/claims/${encodeURIComponent(claimId)}`,
    key,
    { method: 'PATCH', body: JSON.stringify(payload) },
  );
}

export function listProductsPage(
  category: InsuranceCategory | 'all',
  pagination: PaginationParams,
  signal?: AbortSignal,
): Promise<PageResult<Product>> {
  const params = new URLSearchParams(paginationQuery(pagination));
  if (category !== 'all') params.set('category', category);
  return request<PageResult<Product>>(`/products/page?${params.toString()}`, { signal });
}

export function getProductPricingSchema(
  productId: number | string,
  scenario = 'premium_by_coverage',
  signal?: AbortSignal,
): Promise<PricingSchema> {
  const params = new URLSearchParams({ scenario });
  return request<PricingSchema>(
    `/products/${encodeURIComponent(String(productId))}/pricing-schema?${params.toString()}`,
    { signal },
  );
}

export function createPremiumQuote(
  accessToken: string,
  payload: {
    product_id: number;
    scenario?: string;
    answers: Record<string, unknown>;
  },
  signal?: AbortSignal,
): Promise<PremiumQuote> {
  return authorizedRequest<PremiumQuote>('/quotes', accessToken, {
    method: 'POST',
    signal,
    body: JSON.stringify({
      scenario: payload.scenario ?? 'premium_by_coverage',
      product_id: payload.product_id,
      answers: payload.answers,
    }),
  });
}

export function getPremiumQuote(
  accessToken: string,
  quoteId: string,
  signal?: AbortSignal,
): Promise<PremiumQuote> {
  return authorizedRequest<PremiumQuote>(
    `/quotes/${encodeURIComponent(quoteId)}`,
    accessToken,
    { signal },
  );
}

export function listInsurancePlansPage(
  accessToken: string,
  pagination: PaginationParams,
  signal?: AbortSignal,
): Promise<PageResult<InsurancePlan>> {
  return authorizedRequest<PageResult<InsurancePlan>>(
    `/insurance-plans/page?${paginationQuery(pagination)}`,
    accessToken,
    { signal },
  );
}

export function listPoliciesPage(
  accessToken: string,
  pagination: PaginationParams,
  signal?: AbortSignal,
): Promise<PageResult<PolicyRecord>> {
  return authorizedRequest<PageResult<PolicyRecord>>(
    `/policies/page?${paginationQuery(pagination)}`,
    accessToken,
    { signal },
  );
}

export function listOrdersPage(
  accessToken: string,
  pagination: PaginationParams,
  signal?: AbortSignal,
): Promise<PageResult<OrderRecord>> {
  return authorizedRequest<PageResult<OrderRecord>>(
    `/orders/page?${paginationQuery(pagination)}`,
    accessToken,
    { signal },
  );
}

export function listClaimsPage(
  accessToken: string,
  pagination: PaginationParams,
  signal?: AbortSignal,
): Promise<PageResult<ClaimRecord>> {
  return authorizedRequest<PageResult<ClaimRecord>>(
    `/claims/page?${paginationQuery(pagination)}`,
    accessToken,
    { signal },
  );
}

export function listHumanTicketsPage(
  accessToken: string,
  pagination: PaginationParams,
  signal?: AbortSignal,
): Promise<PageResult<HumanTicket>> {
  return authorizedRequest<PageResult<HumanTicket>>(
    `/human-tickets/page?${paginationQuery(pagination)}`,
    accessToken,
    { signal },
  );
}

export function listChatThreadsPage(
  accessToken: string,
  pagination: PaginationParams,
  signal?: AbortSignal,
): Promise<PageResult<ChatThread>> {
  return authorizedRequest<PageResult<ChatThread>>(
    `/chat-threads/page?${paginationQuery(pagination)}`,
    accessToken,
    { signal },
  );
}

export function listAgentTicketsPage(
  key: AgentAuthCredential,
  pagination: PaginationParams,
  status?: string,
  signal?: AbortSignal,
): Promise<PageResult<AgentTicket>> {
  const params = new URLSearchParams(paginationQuery(pagination));
  if (status && status !== 'all') params.set('status', status);
  return agentRequest<PageResult<AgentTicket>>(
    `/agent/human-tickets/page?${params.toString()}`,
    key,
    { signal },
  );
}

export function listAgentClaimsPage(
  key: AgentAuthCredential,
  pagination: PaginationParams,
  status?: string,
  signal?: AbortSignal,
): Promise<PageResult<AgentClaim>> {
  const params = new URLSearchParams(paginationQuery(pagination));
  if (status && status !== 'all') params.set('status', status);
  return agentRequest<PageResult<AgentClaim>>(
    `/agent/claims/page?${params.toString()}`,
    key,
    { signal },
  );
}

export function getProfileSummary(
  accessToken: string,
  signal?: AbortSignal,
): Promise<ProfileAssetsSummary> {
  return authorizedRequest<ProfileAssetsSummary>('/profile/summary', accessToken, { signal });
}

export function listAgentTicketAuditLogs(
  key: AgentAuthCredential,
  ticketId: string,
  signal?: AbortSignal,
): Promise<AgentAuditLogRecord[]> {
  return agentRequest<AgentAuditLogRecord[]>(
    `/agent/human-tickets/${encodeURIComponent(ticketId)}/audit-logs`,
    key,
    { signal },
  );
}

export function listAgentClaimAuditLogs(
  key: AgentAuthCredential,
  claimId: string,
  signal?: AbortSignal,
): Promise<AgentAuditLogRecord[]> {
  return agentRequest<AgentAuditLogRecord[]>(
    `/agent/claims/${encodeURIComponent(claimId)}/audit-logs`,
    key,
    { signal },
  );
}
