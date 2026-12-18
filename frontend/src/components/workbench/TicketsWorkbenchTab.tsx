import { Alert, Button, Select, Table, Tag, Typography } from 'antd';
import type { TableProps } from 'antd';

import {
  AGENT_TICKET_STATUS_OPTIONS,
  agentTicketStatusColor,
  agentTicketStatusLabel,
  formatAgentTicketTime,
} from '../../agentTicketState';
import { DEFAULT_PAGE_SIZE } from '../../api';
import type { TicketStatusFilter } from '../../hooks/useAgentWorkbench';
import type { AgentTicket } from '../../types';

const { Text } = Typography;

interface TicketsWorkbenchTabProps {
  tickets: AgentTicket[];
  ticketPage: number;
  ticketTotal: number;
  loading: boolean;
  error: string | null;
  statusFilter: TicketStatusFilter;
  onStatusFilterChange: (value: TicketStatusFilter) => void;
  onPageChange: (nextPage: number) => void;
  onOpenDetail: (row: AgentTicket) => void;
}

export function TicketsWorkbenchTab({
  tickets,
  ticketPage,
  ticketTotal,
  loading,
  error,
  statusFilter,
  onStatusFilterChange,
  onPageChange,
  onOpenDetail,
}: TicketsWorkbenchTabProps) {
  const columns: TableProps<AgentTicket>['columns'] = [
    {
      title: '工单编号',
      dataIndex: 'id',
      key: 'id',
      width: 140,
      render: (value: string) => <Text code>{value.slice(0, 8)}</Text>,
    },
    { title: '咨询类型', dataIndex: 'category', key: 'category', width: 140 },
    {
      title: '联系人',
      key: 'contact',
      width: 170,
      render: (_: unknown, row: AgentTicket) => (
        <div>
          <div>{row.contact_name ?? '—'}</div>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {row.contact_phone ?? '—'}
          </Text>
        </div>
      ),
    },
    { title: '问题描述', dataIndex: 'reason', key: 'reason', ellipsis: true },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 160,
      render: (value: string) => (
        <Tag color={agentTicketStatusColor(value)}>{agentTicketStatusLabel(value)}</Tag>
      ),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string) => formatAgentTicketTime(value),
    },
    {
      title: '操作',
      key: 'action',
      width: 90,
      render: (_: unknown, row: AgentTicket) => (
        <Button type="link" size="small" onClick={() => onOpenDetail(row)}>
          处理
        </Button>
      ),
    },
  ];

  return (
    <>
      {error ? (
        <Alert
          type="error"
          message={error}
          showIcon
          style={{ marginBottom: 12 }}
        />
      ) : null}
      <div className="agent-toolbar">
        <span>状态筛选：</span>
        <Select<TicketStatusFilter>
          value={statusFilter}
          style={{ width: 200 }}
          onChange={onStatusFilterChange}
          options={[
            { value: 'all', label: '全部状态' },
            ...AGENT_TICKET_STATUS_OPTIONS.map((option) => ({
              value: option.value,
              label: option.label,
            })),
          ]}
        />
        <Text type="secondary">共 {ticketTotal} 条工单</Text>
      </div>
      <Table<AgentTicket>
        rowKey="id"
        columns={columns}
        dataSource={tickets}
        loading={loading}
        scroll={{ x: 1080 }}
        pagination={{
          current: ticketPage,
          pageSize: DEFAULT_PAGE_SIZE,
          total: ticketTotal,
          position: ['bottomCenter'],
          showSizeChanger: false,
          hideOnSinglePage: false,
          showTotal: (total) => `共 ${total} 条`,
          onChange: onPageChange,
        }}
        locale={{ emptyText: '暂无工单' }}
      />
    </>
  );
}
