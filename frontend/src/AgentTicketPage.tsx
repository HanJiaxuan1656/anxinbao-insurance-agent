import {
  Alert,
  Button,
  Card,
  Drawer,
  Input,
  Select,
  Space,
  Table,
  Tag,
  Typography,
} from 'antd';
import type { TableProps } from 'antd';
import { ReloadOutlined, SafetyCertificateOutlined } from '@ant-design/icons';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
  ApiError,
  clearAgentKey,
  listAgentTickets,
  readAgentKey,
  saveAgentKey,
  updateAgentTicket,
} from './api';
import {
  AGENT_TICKET_STATUS_OPTIONS,
  agentTicketStatusColor,
  agentTicketStatusLabel,
  filterAgentTickets,
  formatAgentTicketTime,
  isAgentTicketStatus,
  validateAgentTicketUpdate,
} from './agentTicketState';
import type { AgentTicket, AgentTicketStatus } from './types';

const { Text } = Typography;

type StatusFilter = AgentTicketStatus | 'all';

function gateErrorMessage(reason: unknown, fallback: string): { isGate: boolean; text: string } {
  if (reason instanceof ApiError && (reason.status === 401 || reason.status === 503)) {
    return {
      isGate: true,
      text:
        reason.status === 401
          ? '密钥无效或已失效，请重新输入'
          : '服务端未配置 AGENT_TICKET_KEY，客服接口已禁用',
    };
  }
  return {
    isGate: false,
    text: reason instanceof ApiError ? reason.message : fallback,
  };
}

export function AgentTicketPage() {
  const [keyInput, setKeyInput] = useState('');
  const [agentKey, setAgentKey] = useState(() => readAgentKey());
  const [gateError, setGateError] = useState<string | null>(null);
  const [tickets, setTickets] = useState<AgentTicket[]>([]);
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');
  const [selected, setSelected] = useState<AgentTicket | null>(null);
  const [formStatus, setFormStatus] = useState<AgentTicketStatus>('in_progress');
  const [formNote, setFormNote] = useState('');
  const [formError, setFormError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const listAbortRef = useRef<AbortController | null>(null);
  const initialKeyRef = useRef(agentKey);

  const resetToGate = useCallback((message: string | null) => {
    clearAgentKey();
    setAgentKey('');
    setTickets([]);
    setSelected(null);
    setListError(null);
    setFormError(null);
    setGateError(message);
  }, []);

  const refresh = useCallback(async (key: string) => {
    listAbortRef.current?.abort();
    const controller = new AbortController();
    listAbortRef.current = controller;
    setLoading(true);
    setListError(null);
    setGateError(null);
    try {
      const loaded = await listAgentTickets(key, undefined, controller.signal);
      if (controller.signal.aborted) return;
      setTickets(loaded);
      setSelected((current) =>
        current ? loaded.find((item) => item.id === current.id) ?? null : null,
      );
    } catch (reason) {
      if (
        (reason instanceof DOMException && reason.name === 'AbortError') ||
        controller.signal.aborted
      ) {
        return;
      }
      const { isGate, text } = gateErrorMessage(reason, '工单列表加载失败');
      if (isGate) {
        resetToGate(text);
      } else {
        setListError(text);
      }
    } finally {
      if (listAbortRef.current === controller) {
        listAbortRef.current = null;
        setLoading(false);
      }
    }
  }, [resetToGate]);

  useEffect(() => {
    const storedKey = initialKeyRef.current;
    if (storedKey) {
      void refresh(storedKey);
    }
    return () => {
      listAbortRef.current?.abort();
      listAbortRef.current = null;
    };
  }, [refresh]);

  const visibleTickets = useMemo(
    () => filterAgentTickets(tickets, statusFilter),
    [tickets, statusFilter],
  );

  async function enterWorkbench() {
    const trimmed = keyInput.trim();
    if (!trimmed) {
      setGateError('请输入客服密钥');
      return;
    }
    listAbortRef.current?.abort();
    const controller = new AbortController();
    listAbortRef.current = controller;
    setLoading(true);
    setGateError(null);
    setListError(null);
    try {
      const loaded = await listAgentTickets(trimmed, undefined, controller.signal);
      if (controller.signal.aborted) return;
      saveAgentKey(trimmed);
      setAgentKey(trimmed);
      setTickets(loaded);
      setKeyInput('');
    } catch (reason) {
      if (
        (reason instanceof DOMException && reason.name === 'AbortError') ||
        controller.signal.aborted
      ) {
        return;
      }
      const { text } = gateErrorMessage(reason, '验证客服密钥失败');
      setGateError(text);
    } finally {
      if (listAbortRef.current === controller) {
        listAbortRef.current = null;
        setLoading(false);
      }
    }
  }

  function leaveWorkbench() {
    listAbortRef.current?.abort();
    listAbortRef.current = null;
    resetToGate(null);
  }

  function openDetail(row: AgentTicket) {
    setSelected(row);
    setFormStatus(isAgentTicketStatus(row.status) ? row.status : 'open');
    setFormNote(row.handler_note ?? '');
    setFormError(null);
  }

  async function submitUpdate() {
    if (!selected || !agentKey) return;
    const error = validateAgentTicketUpdate(formStatus, formNote);
    if (error) {
      setFormError(error);
      return;
    }
    setSubmitting(true);
    setFormError(null);
    try {
      const updated = await updateAgentTicket(agentKey, selected.id, {
        status: formStatus,
        handler_note: formNote.trim() || null,
      });
      setTickets((current) =>
        current.map((ticket) => (ticket.id === updated.id ? updated : ticket)),
      );
      setSelected(updated);
      setFormNote(updated.handler_note ?? '');
    } catch (reason) {
      const { isGate, text } = gateErrorMessage(reason, '状态更新失败');
      if (isGate) {
        resetToGate(text);
      } else {
        setFormError(text);
      }
    } finally {
      setSubmitting(false);
    }
  }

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
        <Button type="link" size="small" onClick={() => openDetail(row)}>
          处理
        </Button>
      ),
    },
  ];

  return (
    <div className="agent-page">
      <div className="agent-page__inner">
        <div className="agent-page__header">
          <div>
            <h1>客服工单工作台</h1>
            <p>独立密钥访问 · 工单状态与处理备注</p>
          </div>
          {agentKey ? (
            <Space>
              <Button
                icon={<ReloadOutlined />}
                loading={loading}
                onClick={() => void refresh(agentKey)}
              >
                刷新
              </Button>
              <Button onClick={leaveWorkbench}>退出工作台</Button>
            </Space>
          ) : null}
        </div>

        {!agentKey ? (
          <Card
            className="agent-gate"
            title={
              <span>
                <SafetyCertificateOutlined /> 输入客服密钥
              </span>
            }
          >
            <div className="agent-gate__form">
              {gateError ? <Alert type="error" message={gateError} showIcon /> : null}
              <Input.Password
                value={keyInput}
                autoFocus
                placeholder="请输入 AGENT_TICKET_KEY"
                onChange={(event) => setKeyInput(event.target.value)}
                onPressEnter={() => void enterWorkbench()}
              />
              <Button type="primary" block loading={loading} onClick={() => void enterWorkbench()}>
                进入工作台
              </Button>
              <Text type="secondary" style={{ fontSize: 12 }}>
                密钥仅保存在当前标签页（sessionStorage），关闭标签页即失效。
              </Text>
            </div>
          </Card>
        ) : (
          <>
            {listError ? (
              <Alert type="error" message={listError} showIcon style={{ marginBottom: 12 }} />
            ) : null}
            <div className="agent-toolbar">
              <span>状态筛选：</span>
              <Select<StatusFilter>
                value={statusFilter}
                style={{ width: 200 }}
                onChange={(value) => setStatusFilter(value)}
                options={[
                  { value: 'all', label: '全部状态' },
                  ...AGENT_TICKET_STATUS_OPTIONS.map((option) => ({
                    value: option.value,
                    label: option.label,
                  })),
                ]}
              />
              <Text type="secondary">共 {visibleTickets.length} 条工单</Text>
            </div>
            <Table<AgentTicket>
              rowKey="id"
              columns={columns}
              dataSource={visibleTickets}
              loading={loading}
              scroll={{ x: 1080 }}
              pagination={{ pageSize: 10, showSizeChanger: false }}
              locale={{ emptyText: '暂无工单' }}
            />
          </>
        )}
      </div>

      <Drawer
        open={selected !== null}
        title="工单处理"
        width={560}
        onClose={() => setSelected(null)}
      >
        {selected ? (
          <div className="agent-detail">
            <dl>
              <div>
                <dt>工单编号</dt>
                <dd>{selected.id}</dd>
              </div>
              <div>
                <dt>用户 ID</dt>
                <dd>{selected.user_id}</dd>
              </div>
              <div>
                <dt>咨询类型</dt>
                <dd>{selected.category}</dd>
              </div>
              <div>
                <dt>当前状态</dt>
                <dd>{agentTicketStatusLabel(selected.status)}</dd>
              </div>
              <div>
                <dt>联系姓名</dt>
                <dd>{selected.contact_name ?? '—'}</dd>
              </div>
              <div>
                <dt>联系电话（完整）</dt>
                <dd>{selected.contact_phone ?? '—'}</dd>
              </div>
              <div>
                <dt>关联保单号（完整）</dt>
                <dd>{selected.policy_no ?? '—'}</dd>
              </div>
              <div>
                <dt>方便联系时间</dt>
                <dd>{selected.preferred_time ?? '—'}</dd>
              </div>
              <div className="agent-detail__wide">
                <dt>遇到的问题</dt>
                <dd>{selected.reason}</dd>
              </div>
              <div>
                <dt>创建时间</dt>
                <dd>{formatAgentTicketTime(selected.created_at)}</dd>
              </div>
              <div>
                <dt>最近处理时间</dt>
                <dd>{formatAgentTicketTime(selected.handled_at)}</dd>
              </div>
              <div className="agent-detail__wide">
                <dt>现有处理备注</dt>
                <dd>{selected.handler_note ?? '—'}</dd>
              </div>
            </dl>

            <div className="agent-detail__form">
              {formError ? <Alert type="error" message={formError} showIcon /> : null}
              <label>
                <span>处理状态</span>
                <Select<AgentTicketStatus>
                  value={formStatus}
                  style={{ width: '100%' }}
                  onChange={(value) => setFormStatus(value)}
                  options={AGENT_TICKET_STATUS_OPTIONS.map((option) => ({
                    value: option.value,
                    label: option.label,
                  }))}
                />
              </label>
              <label>
                <span>处理备注 / 反馈内容</span>
                <Input.TextArea
                  value={formNote}
                  autoSize={{ minRows: 3, maxRows: 6 }}
                  maxLength={2000}
                  showCount
                  placeholder="记录联系结果；选择「未解决·向上反馈」时必须填写反馈内容"
                  onChange={(event) => setFormNote(event.target.value)}
                />
              </label>
              <Button type="primary" loading={submitting} onClick={() => void submitUpdate()}>
                提交处理结果
              </Button>
            </div>
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}
