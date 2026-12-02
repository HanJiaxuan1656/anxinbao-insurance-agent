import type {
  ChatHistory,
  ChatInterrupt,
  ChatDecision,
  ChatThread,
  HandoffTicketRead,
  InsuranceCategory,
  PlanDecision,
  PlanInterrupt,
  OperatorHandoffTicket,
  OperatorTicketOutcome,
  OperatorTicketStatus,
  Product,
} from './types';

export const API_BASE = '/api/v1';

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = 'ApiError';
  }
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
    throw new ApiError(error?.message ?? '请求失败，请稍后重试', response.status);
  }
  return response.json() as Promise<T>;
}

async function authorizedBusinessRequest<T>(
  path: string,
  userId: number,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    credentials: 'include',
    headers: {
      'Content-Type': 'application/json',
      'x-user-id': String(userId),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new ApiError(error?.message ?? '请求失败，请稍后重试', response.status);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return response.json() as Promise<T>;
}

async function agentRequest<T>(
  path: string,
  userId: number,
  init?: RequestInit,
): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      'x-user-id': String(userId),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null);
    throw new ApiError(error?.detail ?? error?.message ?? '请求失败，请稍后重试', response.status);
  }
  if (response.status === 204) {
    return undefined as T;
  }
  return response.json() as Promise<T>;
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

export function markPlanItemInsured(
  userId: number,
  planId: string,
  itemId: string,
): Promise<unknown> {
  return authorizedBusinessRequest<unknown>(
    `/insurance-plans/${encodeURIComponent(planId)}/items/${encodeURIComponent(itemId)}/insured`,
    userId,
    { method: 'PATCH' },
  );
}

export function getInsurancePlan(
  userId: number,
  planId: string,
  signal?: AbortSignal,
): Promise<unknown> {
  return authorizedBusinessRequest<unknown>(
    `/insurance-plans/${encodeURIComponent(planId)}`,
    userId,
    { signal },
  );
}

export function getHumanTicket(
  userId: number,
  ticketId: string,
  signal?: AbortSignal,
): Promise<HandoffTicketRead> {
  return agentRequest<HandoffTicketRead>(
    `/human-tickets/${encodeURIComponent(ticketId)}`,
    userId,
    { signal },
  );
}

export function listOperatorTickets(
  token: string,
  status?: OperatorTicketStatus | 'all',
  signal?: AbortSignal,
): Promise<OperatorHandoffTicket[]> {
  const params = new URLSearchParams();
  if (status && status !== 'all') params.set('status', status);
  const query = params.toString();
  return request<OperatorHandoffTicket[]>(
    `/operator/human-tickets${query ? `?${query}` : ''}`,
    {
      signal,
      headers: { Authorization: `Bearer ${token}` },
    },
  );
}

export function updateOperatorTicketStatus(
  token: string,
  ticketId: string,
  status: OperatorTicketStatus,
  signal?: AbortSignal,
): Promise<OperatorHandoffTicket> {
  return request<OperatorHandoffTicket>(
    `/operator/human-tickets/${encodeURIComponent(ticketId)}`,
    {
      method: 'PATCH',
      signal,
      headers: { Authorization: `Bearer ${token}` },
      body: JSON.stringify({ status }),
    },
  );
}

export function createOperatorTicketEvent(
  token: string,
  ticketId: string,
  event: {
    outcome: OperatorTicketOutcome;
    note?: string;
    follow_up_at?: string;
  },
  signal?: AbortSignal,
): Promise<OperatorHandoffTicket> {
  return request<OperatorHandoffTicket>(
    '/operator/human-tickets/' + encodeURIComponent(ticketId) + '/events',
    {
      method: 'POST',
      signal,
      headers: { Authorization: 'Bearer ' + token },
      body: JSON.stringify(event),
    },
  );
}

export function listChatThreads(userId: number): Promise<ChatThread[]> {
  return agentRequest<ChatThread[]>('/chat-threads', userId);
}

export function createChatThread(userId: number, title = '保险咨询'): Promise<ChatThread> {
  return agentRequest<ChatThread>('/chat-threads', userId, {
    method: 'POST',
    body: JSON.stringify({ title }),
  });
}

export function getChatHistory(
  userId: number,
  threadId: string,
  signal?: AbortSignal,
): Promise<ChatHistory> {
  return agentRequest<ChatHistory>(`/chat-threads/${threadId}/messages`, userId, { signal });
}

export function renameChatThread(
  userId: number,
  threadId: string,
  title: string,
): Promise<ChatThread> {
  return agentRequest<ChatThread>(`/chat-threads/${threadId}`, userId, {
    method: 'PATCH',
    body: JSON.stringify({ title }),
  });
}

export async function deleteChatThread(userId: number, threadId: string): Promise<void> {
  await agentRequest<void>(`/chat-threads/${threadId}`, userId, {
    method: 'DELETE',
  });
}

export async function streamChat(
  userId: number,
  threadId: string,
  input: { message?: string; decision?: ChatDecision | PlanDecision },
  handlers: {
    onMessage: (chunk: string) => void;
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
      'x-user-id': String(userId),
    },
    body: JSON.stringify({ thread_id: threadId, ...input }),
  });
  if (!response.ok || !response.body) {
    const error = await response.json().catch(() => null);
    throw new ApiError(error?.detail ?? error?.message ?? '消息发送失败，请稍后重试', response.status);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let completed = false;
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split(/\r?\n\r?\n/);
    buffer = parts.pop() ?? '';
    parts.forEach((eventText) => {
      if (handleSseEvent(eventText, handlers)) completed = true;
    });
  }
  buffer += decoder.decode();
  if (buffer.trim()) {
    if (handleSseEvent(buffer, handlers)) completed = true;
  }
  signal?.throwIfAborted();
  if (!completed) {
    throw new ApiError('回复连接已中断，请刷新会话后核对最新方案。', 502);
  }
}

function handleSseEvent(
  eventText: string,
  handlers: {
    onMessage: (chunk: string) => void;
    onAdditionalInfo?: (info: unknown) => void;
    onInterrupt?: (interrupt: ChatInterrupt) => void;
  },
): boolean {
  const lines = eventText.split(/\r?\n/);
  const event = lines.find((line) => line.startsWith('event:'))?.slice(6).trim();
  const data = lines
    .filter((line) => line.startsWith('data:'))
    .map((line) => line.slice(5).trimStart())
    .join('\n');
  if (event === 'done') return true;
  if (!data) return false;
  if (event === 'message') {
    handlers.onMessage(parseSseMessage(data));
    return false;
  }
  if (event === 'interrupt') {
    const interrupt = parseInterrupt(data);
    if (interrupt) handlers.onInterrupt?.(interrupt);
    return false;
  }
  if (event === 'additional_info') {
    handlers.onAdditionalInfo?.(parseJsonLike(data) ?? data);
    return false;
  }
  if (event === 'error') {
    const parsed = parseJsonLike(data) as { message?: string } | null;
    throw new ApiError(parsed?.message ?? data, 500);
  }
  return false;
}

function parseSseMessage(data: string): string {
  try {
    const value = JSON.parse(data) as unknown;
    return typeof value === 'string' ? value : JSON.stringify(value);
  } catch {
    return data;
  }
}

export function parseChatInterrupt(data: unknown): ChatInterrupt | null {
  const parsed = typeof data === 'string' ? parseJsonLike(data) : data;
  const value = Array.isArray(parsed) ? parsed[0] : parsed;
  if (!value || typeof value !== 'object') return null;
  const candidate = value as Record<string, unknown>;
  if (candidate.type === 'human_handoff_confirmation') {
    if (!isHandoffTicketDetails(candidate.ticket) || typeof candidate.confirm_info !== 'string') return null;
    const actions = normalizeActions(candidate.actions ?? candidate.action);
    if (actions.length === 0) return null;
    return {
      type: 'human_handoff_confirmation',
      ...(typeof candidate.draft_id === 'string' ? { draft_id: candidate.draft_id } : {}),
      ticket: candidate.ticket as unknown as import('./types').HandoffTicketDetails,
      confirm_info: candidate.confirm_info,
      actions,
    };
  }
  if (candidate.type !== undefined && candidate.type !== 'plan_confirmation') return null;
  if (!('plan' in candidate) || typeof candidate.confirm_info !== 'string') return null;
  return {
    ...(typeof candidate.type === 'string' ? { type: candidate.type as 'plan_confirmation' } : {}),
    ...(typeof candidate.draft_id === 'string' ? { draft_id: candidate.draft_id } : {}),
    plan: candidate.plan,
    confirm_info: candidate.confirm_info,
    action: normalizeActions(candidate.action),
  };
}

function parseInterrupt(data: string): ChatInterrupt | null {
  return parseChatInterrupt(data);
}

function normalizeActions(raw: unknown): PlanInterrupt['action'] {
  const values = Array.isArray(raw) ? raw : ['approve', 'reject', 'discard'];
  return values.filter((item): item is PlanInterrupt['action'][number] =>
    item === 'approve' || item === 'reject' || item === 'discard',
  );
}

function isHandoffTicketDetails(raw: unknown): raw is Record<string, string | null | undefined> {
  if (!raw || typeof raw !== 'object') return false;
  const ticket = raw as Record<string, unknown>;
  return typeof ticket.category === 'string'
    && typeof ticket.reason === 'string'
    && Object.entries(ticket).every(([key, value]) =>
      ['category', 'reason', 'contact_name', 'contact_phone', 'policy_no', 'preferred_time'].includes(key)
        ? value === null || value === undefined || typeof value === 'string'
        : true,
    );
}

function parseJsonLike(data: string): unknown {
  try {
    return JSON.parse(data);
  } catch {
    return null;
  }
}
