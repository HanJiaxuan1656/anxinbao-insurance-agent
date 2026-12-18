import { ReloadOutlined } from '@ant-design/icons';
import { Alert, Button, Drawer, Empty, Spin, Tag } from 'antd';

import {
  agentTicketStatusColor,
  agentTicketStatusLabel,
  formatAgentTicketTime,
} from '../../agentTicketState';
import type { HumanTicket } from '../../types';
import { formatThreadTime } from './advisorFormatters';

interface TicketsDrawerProps {
  open: boolean;
  loading: boolean;
  error: string | null;
  tickets: HumanTicket[];
  onClose: () => void;
  onRefresh: () => void;
}

export function TicketsDrawer({
  open,
  loading,
  error,
  tickets,
  onClose,
  onRefresh,
}: TicketsDrawerProps) {
  return (
    <Drawer
      open={open}
      title="人工服务工单"
      width={460}
      onClose={onClose}
      extra={
        <Button
          type="text"
          icon={<ReloadOutlined />}
          aria-label="刷新工单"
          onClick={onRefresh}
        />
      }
    >
      {loading ? (
        <div className="chat-loading">
          <Spin />
        </div>
      ) : null}
      {error ? <Alert type="error" showIcon message={error} /> : null}
      {!loading && !error && tickets.length === 0 ? (
        <Empty description="暂无人工服务工单" />
      ) : null}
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
                <dd>{formatThreadTime(ticket.created_at)}</dd>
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
    </Drawer>
  );
}
