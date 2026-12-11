import assert from 'node:assert/strict';
import test from 'node:test';

import {
  AGENT_TICKET_STATUS_OPTIONS,
  agentTicketStatusColor,
  agentTicketStatusLabel,
  filterAgentTickets,
  formatAgentTicketTime,
  isAgentTicketStatus,
  validateAgentTicketUpdate,
} from '../src/agentTicketState.ts';
import type { AgentTicket } from '../src/types.ts';

function ticket(status: string, id: string): AgentTicket {
  return {
    id,
    thread_id: 'thread-1',
    user_id: 1,
    category: '理赔咨询',
    reason: '我想咨询住院理赔材料',
    contact_name: '张三',
    contact_phone: '13812345678',
    policy_no: null,
    preferred_time: null,
    status,
    handler_note: null,
    handled_at: null,
    created_at: '2026-12-10T10:00:00Z',
    updated_at: '2026-12-10T10:00:00Z',
  };
}

test('六种状态与标签映射完整', () => {
  assert.deepEqual(
    AGENT_TICKET_STATUS_OPTIONS.map((option) => option.value),
    ['open', 'in_progress', 'unreachable', 'escalated', 'resolved', 'closed'],
  );
  assert.equal(agentTicketStatusLabel('escalated'), '未解决·向上反馈');
  assert.equal(agentTicketStatusLabel('unreachable'), '电话未接通');
  assert.equal(agentTicketStatusColor('resolved'), 'success');
  assert.equal(agentTicketStatusColor('unknown-status'), 'default');
  assert.equal(agentTicketStatusLabel('unknown-status'), 'unknown-status');
});

test('状态合法性判断', () => {
  assert.equal(isAgentTicketStatus('open'), true);
  assert.equal(isAgentTicketStatus('escalated'), true);
  assert.equal(isAgentTicketStatus('reject'), false);
  assert.equal(isAgentTicketStatus(''), false);
});

test('状态筛选：all 返回全部，指定状态只返回匹配项', () => {
  const tickets = [
    ticket('open', 't1'),
    ticket('escalated', 't2'),
    ticket('open', 't3'),
  ];
  assert.equal(filterAgentTickets(tickets, 'all').length, 3);
  assert.deepEqual(
    filterAgentTickets(tickets, 'open').map((item) => item.id),
    ['t1', 't3'],
  );
  assert.deepEqual(
    filterAgentTickets(tickets, 'escalated').map((item) => item.id),
    ['t2'],
  );
});

test('处理提交校验：向上反馈必须填反馈内容', () => {
  assert.equal(validateAgentTicketUpdate('resolved', ''), null);
  assert.equal(validateAgentTicketUpdate('escalated', '  '), '「未解决·向上反馈」必须填写反馈内容');
  assert.equal(validateAgentTicketUpdate('escalated', '已上报理赔组'), null);
  assert.equal(validateAgentTicketUpdate('unknown', '备注'), '请选择有效的处理状态');
});

test('时间格式化：空值显示占位，非法值原样返回', () => {
  assert.equal(formatAgentTicketTime(null), '—');
  assert.equal(formatAgentTicketTime(undefined), '—');
  assert.equal(formatAgentTicketTime(''), '—');
  assert.equal(formatAgentTicketTime('not-a-date'), 'not-a-date');
});
