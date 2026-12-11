import type { AgentTicket, AgentTicketStatus } from './types';

export interface AgentTicketStatusOption {
  value: AgentTicketStatus;
  label: string;
  color: string;
}

export const AGENT_TICKET_STATUS_OPTIONS: AgentTicketStatusOption[] = [
  { value: 'open', label: '待受理', color: 'default' },
  { value: 'in_progress', label: '处理中', color: 'processing' },
  { value: 'unreachable', label: '电话未接通', color: 'warning' },
  { value: 'escalated', label: '未解决·向上反馈', color: 'error' },
  { value: 'resolved', label: '已解决', color: 'success' },
  { value: 'closed', label: '已关闭', color: 'default' },
];

const STATUS_MAP = new Map<AgentTicketStatus, AgentTicketStatusOption>(
  AGENT_TICKET_STATUS_OPTIONS.map((option) => [option.value, option]),
);

export function isAgentTicketStatus(value: string): value is AgentTicketStatus {
  return STATUS_MAP.has(value as AgentTicketStatus);
}

export function agentTicketStatusLabel(status: string): string {
  return STATUS_MAP.get(status as AgentTicketStatus)?.label ?? status;
}

export function agentTicketStatusColor(status: string): string {
  return STATUS_MAP.get(status as AgentTicketStatus)?.color ?? 'default';
}

export function filterAgentTickets(
  tickets: AgentTicket[],
  status: AgentTicketStatus | 'all',
): AgentTicket[] {
  if (status === 'all') return tickets;
  return tickets.filter((ticket) => ticket.status === status);
}

export function validateAgentTicketUpdate(status: string, note: string): string | null {
  if (!isAgentTicketStatus(status)) return '请选择有效的处理状态';
  if (status === 'escalated' && !note.trim()) {
    return '「未解决·向上反馈」必须填写反馈内容';
  }
  return null;
}

export function formatAgentTicketTime(value: string | null | undefined): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('zh-CN', { hour12: false });
}
