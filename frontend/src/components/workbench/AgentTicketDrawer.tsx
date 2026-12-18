import { Alert, Button, Drawer, Input, Select } from 'antd';

import {
  AGENT_TICKET_STATUS_OPTIONS,
  agentTicketStatusLabel,
  formatAgentTicketTime,
} from '../../agentTicketState';
import type { AgentAuditLogRecord, AgentTicket, AgentTicketStatus } from '../../types';
import { AgentAuditTrail } from './AgentAuditTrail';

interface AgentTicketDrawerProps {
  ticket: AgentTicket | null;
  formStatus: AgentTicketStatus;
  formNote: string;
  formError: string | null;
  submitting: boolean;
  auditLogs: AgentAuditLogRecord[];
  onClose: () => void;
  onStatusChange: (status: AgentTicketStatus) => void;
  onNoteChange: (note: string) => void;
  onSubmit: () => void;
}

export function AgentTicketDrawer({
  ticket,
  formStatus,
  formNote,
  formError,
  submitting,
  auditLogs,
  onClose,
  onStatusChange,
  onNoteChange,
  onSubmit,
}: AgentTicketDrawerProps) {
  return (
    <Drawer
      open={ticket !== null}
      title="工单处理"
      width={560}
      onClose={onClose}
    >
      {ticket ? (
        <div className="agent-detail">
          <dl>
            <div>
              <dt>工单编号</dt>
              <dd>{ticket.id}</dd>
            </div>
            <div>
              <dt>用户 ID</dt>
              <dd>{ticket.user_id}</dd>
            </div>
            <div>
              <dt>咨询类型</dt>
              <dd>{ticket.category}</dd>
            </div>
            <div>
              <dt>当前状态</dt>
              <dd>{agentTicketStatusLabel(ticket.status)}</dd>
            </div>
            <div>
              <dt>联系姓名</dt>
              <dd>{ticket.contact_name ?? '—'}</dd>
            </div>
            <div>
              <dt>联系电话（完整）</dt>
              <dd>{ticket.contact_phone ?? '—'}</dd>
            </div>
            <div>
              <dt>关联保单号（完整）</dt>
              <dd>{ticket.policy_no ?? '—'}</dd>
            </div>
            <div>
              <dt>方便联系时间</dt>
              <dd>{ticket.preferred_time ?? '—'}</dd>
            </div>
            <div className="agent-detail__wide">
              <dt>遇到的问题</dt>
              <dd>{ticket.reason}</dd>
            </div>
            <div>
              <dt>创建时间</dt>
              <dd>{formatAgentTicketTime(ticket.created_at)}</dd>
            </div>
            <div>
              <dt>最近处理时间</dt>
              <dd>{formatAgentTicketTime(ticket.handled_at)}</dd>
            </div>
            <div className="agent-detail__wide">
              <dt>现有处理备注</dt>
              <dd>{ticket.handler_note ?? '—'}</dd>
            </div>
          </dl>

          <div className="agent-detail__form">
            {formError ? <Alert type="error" message={formError} showIcon /> : null}
            <label>
              <span>处理状态</span>
              <Select<AgentTicketStatus>
                disabled={submitting}
                value={formStatus}
                style={{ width: '100%' }}
                onChange={onStatusChange}
                options={AGENT_TICKET_STATUS_OPTIONS.map((option) => ({
                  value: option.value,
                  label: option.label,
                }))}
              />
            </label>
            <label>
              <span>处理备注 / 反馈内容</span>
              <Input.TextArea
                disabled={submitting}
                value={formNote}
                autoSize={{ minRows: 3, maxRows: 6 }}
                maxLength={2000}
                showCount
                placeholder="记录联系结果；选择「未解决·向上反馈」时必须填写反馈内容"
                onChange={(event) => onNoteChange(event.target.value)}
              />
            </label>
            <Button
              type="primary"
              loading={submitting}
              onClick={onSubmit}
            >
              提交处理结果
            </Button>
          </div>

          <AgentAuditTrail logs={auditLogs} />
        </div>
      ) : null}
    </Drawer>
  );
}
