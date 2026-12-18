import { Alert, Button, Select, Table, Tag, Typography } from 'antd';
import type { TableProps } from 'antd';

import { AGENT_CLAIM_STATUS_OPTIONS } from '../../agentClaimState';
import { formatAgentTicketTime } from '../../agentTicketState';
import { DEFAULT_PAGE_SIZE } from '../../api';
import { formatCategoryLabel } from '../../categoryLabels';
import type { ClaimStatusFilter } from '../../hooks/useAgentWorkbench';
import { claimStatusColor, claimStatusLabel, formatMoney } from '../../profileState';
import type { AgentClaim } from '../../types';

const { Text } = Typography;

interface ClaimsWorkbenchTabProps {
  claims: AgentClaim[];
  claimPage: number;
  claimTotal: number;
  loading: boolean;
  error: string | null;
  statusFilter: ClaimStatusFilter;
  onStatusFilterChange: (value: ClaimStatusFilter) => void;
  onPageChange: (nextPage: number) => void;
  onOpenDetail: (row: AgentClaim) => void;
}

export function ClaimsWorkbenchTab({
  claims,
  claimPage,
  claimTotal,
  loading,
  error,
  statusFilter,
  onStatusFilterChange,
  onPageChange,
  onOpenDetail,
}: ClaimsWorkbenchTabProps) {
  const columns: TableProps<AgentClaim>['columns'] = [
    {
      title: '案件号',
      key: 'claim_number',
      width: 185,
      render: (_: unknown, row: AgentClaim) => (
        <Text code>{row.claim_number ?? row.id.slice(0, 8)}</Text>
      ),
    },
    {
      title: '申请人',
      key: 'applicant',
      width: 150,
      render: (_: unknown, row: AgentClaim) => (
        <div>
          <div>{row.display_name || row.username || `用户 #${row.user_id}`}</div>
          <Text type="secondary" style={{ fontSize: 12 }}>
            ID: {row.user_id}
          </Text>
        </div>
      ),
    },
    {
      title: '关联保单与产品',
      key: 'policy',
      width: 220,
      render: (_: unknown, row: AgentClaim) => (
        <div>
          <div>{row.product_name ?? '保险产品'}</div>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {row.policy_number ?? '—'}
          </Text>
        </div>
      ),
    },
    {
      title: '险种',
      dataIndex: 'claim_type',
      key: 'claim_type',
      width: 96,
      render: (value: string) => <Tag>{formatCategoryLabel(value)}</Tag>,
    },
    {
      title: '申请金额',
      dataIndex: 'requested_amount',
      key: 'requested_amount',
      width: 135,
      render: (value: string | number | null) => value == null ? '未记录' : formatMoney(value),
    },
    {
      title: '核定金额',
      dataIndex: 'approved_amount',
      key: 'approved_amount',
      width: 135,
      render: (value: string | number | null) => value == null ? '—' : formatMoney(value),
    },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 105,
      render: (value: string) => (
        <Tag color={claimStatusColor(value)}>{claimStatusLabel(value)}</Tag>
      ),
    },
    {
      title: '报案时间',
      dataIndex: 'submitted_at',
      key: 'submitted_at',
      width: 170,
      render: (value: string) => formatAgentTicketTime(value),
    },
    {
      title: '操作',
      key: 'action',
      width: 90,
      render: (_: unknown, row: AgentClaim) => (
        <Button type="link" size="small" onClick={() => onOpenDetail(row)}>
          {row.status === 'paid' ? '查看' : '审核'}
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
        <Select<ClaimStatusFilter>
          value={statusFilter}
          style={{ width: 200 }}
          onChange={onStatusFilterChange}
          options={[
            { value: 'all', label: '全部状态' },
            ...AGENT_CLAIM_STATUS_OPTIONS.map((option) => ({
              value: option.value,
              label: option.label,
            })),
          ]}
        />
        <Text type="secondary">共 {claimTotal} 条理赔案件</Text>
      </div>
      <Table<AgentClaim>
        rowKey="id"
        columns={columns}
        dataSource={claims}
        loading={loading}
        scroll={{ x: 1120 }}
        pagination={{
          current: claimPage,
          pageSize: DEFAULT_PAGE_SIZE,
          total: claimTotal,
          position: ['bottomCenter'],
          showSizeChanger: false,
          hideOnSinglePage: false,
          showTotal: (total) => `共 ${total} 条`,
          onChange: onPageChange,
        }}
        locale={{ emptyText: '暂无理赔案件' }}
      />
    </>
  );
}
