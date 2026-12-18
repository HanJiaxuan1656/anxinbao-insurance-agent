import { Button, Empty, Spin, Tag } from 'antd';

import {
  agentTicketStatusColor,
  agentTicketStatusLabel,
  formatAgentTicketTime,
} from '../../agentTicketState';
import type { HumanTicket } from '../../types';

interface TicketsTabProps {
  loading: boolean;
  tickets: HumanTicket[];
  onGoAdvisor: () => void;
}

export function TicketsTab({ loading, tickets, onGoAdvisor }: TicketsTabProps) {
  if (loading) {
    return (
      <div className="chat-loading">
        <Spin />
      </div>
    );
  }
  if (tickets.length === 0) {
    return (
      <Empty description="暂无人工服务工单，需要人工协助时可在智能顾问对话中回复「转人工」">
        <Button type="primary" onClick={onGoAdvisor}>
          去联系客服顾问
        </Button>
      </Empty>
    );
  }
  return (
    <div className="ticket-list">
      {tickets.map((ticket) => (
        <div className="ticket-item" key={ticket.id}>
          <div className="ticket-item__top">
            <strong>{ticket.category}</strong>
            <Tag color={agentTicketStatusColor(ticket.status)}>
              {agentTicketStatusLabel(ticket.status)}
            </Tag>
          </div>
          <p>{ticket.reason}</p>
          <dl>
            <div>
              <dt>工单编号</dt>
              <dd title={ticket.id}>{ticket.id.slice(0, 8)}</dd>
            </div>
            <div>
              <dt>提交时间</dt>
              <dd>{formatAgentTicketTime(ticket.created_at)}</dd>
            </div>
            {ticket.contact_name ? (
              <div>
                <dt>联系人</dt>
                <dd>{ticket.contact_name}</dd>
              </div>
            ) : null}
            {ticket.contact_phone ? (
              <div>
                <dt>联系电话</dt>
                <dd>{ticket.contact_phone}</dd>
              </div>
            ) : null}
            {ticket.policy_no ? (
              <div>
                <dt>关联保单号</dt>
                <dd>{ticket.policy_no}</dd>
              </div>
            ) : null}
            {ticket.preferred_time ? (
              <div>
                <dt>方便联系时间</dt>
                <dd>{ticket.preferred_time}</dd>
              </div>
            ) : null}
            {ticket.handled_at ? (
              <div>
                <dt>最近处理时间</dt>
                <dd>{formatAgentTicketTime(ticket.handled_at)}</dd>
              </div>
            ) : null}
            {ticket.handler_note ? (
              <div className="ticket-item__wide">
                <dt>客服处理说明</dt>
                <dd>{ticket.handler_note}</dd>
              </div>
            ) : null}
          </dl>
          <small>手机号与保单号在接口返回时已脱敏</small>
        </div>
      ))}
    </div>
  );
}
