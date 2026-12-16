import {
  Alert,
  Button,
  Card,
  Drawer,
  Input,
  Select,
  Space,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd';
import type { TableProps } from 'antd';
import {
  ArrowLeftOutlined,
  AuditOutlined,
  CustomerServiceOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
} from '@ant-design/icons';
import { useCallback, useEffect, useRef, useState } from 'react';

import {
  AGENT_CLAIM_STATUS_OPTIONS,
  getAllowedClaimNextStatuses,
  isAgentClaimStatus,
  validateAgentClaimUpdate,
} from './agentClaimState';
import {
  AGENT_TICKET_STATUS_OPTIONS,
  agentTicketStatusColor,
  agentTicketStatusLabel,
  formatAgentTicketTime,
  isAgentTicketStatus,
  validateAgentTicketUpdate,
} from './agentTicketState';
import {
  ApiError,
  clearAgentKey,
  listAgentClaimsPage,
  listAgentTicketsPage,
  DEFAULT_PAGE_SIZE,
  readAgentKey,
  saveAgentKey,
  updateAgentClaim,
  updateAgentTicket,
} from './api';
import { formatCategoryLabel } from './categoryLabels';
import { loadValidPage } from './paginationState';
import { createEditorScope } from './workbenchState';
import { claimStatusColor, claimStatusLabel, formatMoney } from './profileState';
import type {
  AgentClaim,
  AgentTicket,
  AgentTicketStatus,
  ClaimStatus,
} from './types';

const { Text } = Typography;

const DEFAULT_AGENT_TICKET_KEY =
  import.meta.env.VITE_AGENT_TICKET_KEY || 'hm-insurance-agent-key-change-me';

type WorkbenchTab = 'tickets' | 'claims';
type TicketStatusFilter = AgentTicketStatus | 'all';
type ClaimStatusFilter = ClaimStatus | 'all';

function gateErrorMessage(reason: unknown, fallback: string): { isGate: boolean; text: string } {
  if (reason instanceof ApiError && (reason.status === 401 || reason.status === 503)) {
    return {
      isGate: true,
      text:
        reason.status === 401
          ? '密钥无效或已失效，请重新输入'
          : '服务端未配置 AGENT_TICKET_KEY，后台工作台接口已禁用',
    };
  }
  return {
    isGate: false,
    text: reason instanceof ApiError ? reason.message : fallback,
  };
}

interface AgentTicketPageProps {
  initialTab?: WorkbenchTab;
  onBackHome?: () => void;
}

export function AgentTicketPage({
  initialTab = 'tickets',
  onBackHome,
}: AgentTicketPageProps) {
  const [activeTab, setActiveTab] = useState<WorkbenchTab>(initialTab);
  const [keyInput, setKeyInput] = useState(DEFAULT_AGENT_TICKET_KEY);
  const [agentKey, setAgentKey] = useState(() => readAgentKey());
  const [gateError, setGateError] = useState<string | null>(null);

  // 人工工单状态
  const [tickets, setTickets] = useState<AgentTicket[]>([]);
  const [ticketPage, setTicketPage] = useState(1);
  const [ticketTotal, setTicketTotal] = useState(0);
  const [ticketsLoaded, setTicketsLoaded] = useState(false);
  const [loadingTickets, setLoadingTickets] = useState(false);
  const [ticketsError, setTicketsError] = useState<string | null>(null);
  const [ticketStatusFilter, setTicketStatusFilter] = useState<TicketStatusFilter>('all');
  const [selectedTicket, setSelectedTicket] = useState<AgentTicket | null>(null);
  const [ticketFormStatus, setTicketFormStatus] = useState<AgentTicketStatus>('in_progress');
  const [ticketFormNote, setTicketFormNote] = useState('');
  const [ticketFormError, setTicketFormError] = useState<string | null>(null);
  const [submittingTicket, setSubmittingTicket] = useState(false);

  // 理赔审核状态
  const [claims, setClaims] = useState<AgentClaim[]>([]);
  const [claimPage, setClaimPage] = useState(1);
  const [claimTotal, setClaimTotal] = useState(0);
  const [claimsLoaded, setClaimsLoaded] = useState(false);
  const [loadingClaims, setLoadingClaims] = useState(false);
  const [claimsError, setClaimsError] = useState<string | null>(null);
  const [claimStatusFilter, setClaimStatusFilter] = useState<ClaimStatusFilter>('all');
  const [selectedClaim, setSelectedClaim] = useState<AgentClaim | null>(null);
  const [claimFormStatus, setClaimFormStatus] = useState<ClaimStatus>('reviewing');
  const [claimFormAmount, setClaimFormAmount] = useState('');
  const [claimFormNote, setClaimFormNote] = useState('');
  const [claimFormError, setClaimFormError] = useState<string | null>(null);
  const [submittingClaim, setSubmittingClaim] = useState(false);

  const [ticketEditor] = useState(createEditorScope);
  const [claimEditor] = useState(createEditorScope);
  const ticketAbortRef = useRef<AbortController | null>(null);
  const claimAbortRef = useRef<AbortController | null>(null);
  const initialKeyRef = useRef(agentKey);
  const initialTabRef = useRef(initialTab);

  const resetToGate = useCallback((message: string | null) => {
    clearAgentKey();
    ticketEditor.reset();
    claimEditor.reset();
    setSubmittingTicket(false);
    setSubmittingClaim(false);
    ticketAbortRef.current?.abort();
    claimAbortRef.current?.abort();
    ticketAbortRef.current = null;
    claimAbortRef.current = null;
    setLoadingTickets(false);
    setLoadingClaims(false);
    setTicketStatusFilter('all');
    setClaimStatusFilter('all');
    setAgentKey('');
    setTickets([]);
    setTicketsLoaded(false);
    setSelectedTicket(null);
    setTicketsError(null);
    setTicketFormError(null);
    setClaims([]);
    setClaimsLoaded(false);
    setSelectedClaim(null);
    setClaimsError(null);
    setClaimFormError(null);
    setGateError(message);
  }, [claimEditor, ticketEditor]);

  const refreshTickets = useCallback(
    async (key: string, targetPage = 1, status: TicketStatusFilter = 'all', afterUpdate = false) => {
      // 同页提交后的补查不能使另一条记录正在进行的提交失效。
      if (!afterUpdate) ticketEditor.changeList();
      const view = ticketEditor.capture();
      ticketAbortRef.current?.abort();
      const controller = new AbortController();
      ticketAbortRef.current = controller;
      setLoadingTickets(true);
      setTicketsError(null);
      setGateError(null);
      try {
        const result = await loadValidPage(targetPage, (page) => listAgentTicketsPage(
          key, { page, page_size: DEFAULT_PAGE_SIZE }, status, controller.signal,
        ), controller.signal);
        if (controller.signal.aborted) return;
        setTickets(result.items);
        setTicketTotal(result.total);
        setTicketPage(result.page);
        setTicketsLoaded(true);
        if (!afterUpdate && view.isCurrent() && !result.items.some((item) => item.id === view.id)) {
          ticketEditor.close();
          setSelectedTicket(null);
        }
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
          setTicketsError(text);
        }
      } finally {
        if (ticketAbortRef.current === controller) {
          ticketAbortRef.current = null;
          setLoadingTickets(false);
        }
      }
    },
    [ticketEditor, resetToGate],
  );

  const refreshClaims = useCallback(
    async (key: string, targetPage = 1, status: ClaimStatusFilter = 'all', afterUpdate = false) => {
      // 同页提交后的补查不能使另一条记录正在进行的提交失效。
      if (!afterUpdate) claimEditor.changeList();
      const view = claimEditor.capture();
      claimAbortRef.current?.abort();
      const controller = new AbortController();
      claimAbortRef.current = controller;
      setLoadingClaims(true);
      setClaimsError(null);
      setGateError(null);
      try {
        const result = await loadValidPage(targetPage, (page) => listAgentClaimsPage(
          key, { page, page_size: DEFAULT_PAGE_SIZE }, status, controller.signal,
        ), controller.signal);
        if (controller.signal.aborted) return;
        setClaims(result.items);
        setClaimTotal(result.total);
        setClaimPage(result.page);
        setClaimsLoaded(true);
        // 列表刷新不能把表单的原版本替换成新版本，否则旧输入会覆盖新审核。
        if (!afterUpdate && view.isCurrent() && !result.items.some((item) => item.id === view.id)) {
          claimEditor.close();
          setSelectedClaim(null);
        }
      } catch (reason) {
        if (
          (reason instanceof DOMException && reason.name === 'AbortError') ||
          controller.signal.aborted
        ) {
          return;
        }
        const { isGate, text } = gateErrorMessage(reason, '理赔列表加载失败');
        if (isGate) {
          resetToGate(text);
        } else {
          setClaimsError(text);
        }
      } finally {
        if (claimAbortRef.current === controller) {
          claimAbortRef.current = null;
          setLoadingClaims(false);
        }
      }
    },
    [claimEditor, resetToGate],
  );

  useEffect(() => {
    const storedKey = initialKeyRef.current;
    if (storedKey) {
      if (initialTabRef.current === 'claims') {
        void refreshClaims(storedKey);
      } else {
        void refreshTickets(storedKey);
      }
    }
    return () => {
      ticketEditor.reset();
      claimEditor.reset();
      ticketAbortRef.current?.abort();
      ticketAbortRef.current = null;
      claimAbortRef.current?.abort();
      claimAbortRef.current = null;
    };
  }, [claimEditor, refreshClaims, refreshTickets, ticketEditor]);

  function handleTabChange(nextTab: WorkbenchTab) {
    setActiveTab(nextTab);
    const nextPath = nextTab === 'claims' ? '/agent/claims' : '/agent/tickets';
    if (window.location.pathname !== nextPath) {
      window.history.replaceState({}, '', nextPath);
    }
    if (!agentKey) return;
    if (nextTab === 'claims' && !claimsLoaded && !loadingClaims) {
      void refreshClaims(agentKey, claimPage, claimStatusFilter);
    } else if (nextTab === 'tickets' && !ticketsLoaded && !loadingTickets) {
      void refreshTickets(agentKey, ticketPage, ticketStatusFilter);
    }
  }

  async function enterWorkbench() {
    const trimmed = keyInput.trim();
    if (!trimmed) {
      setGateError('请输入客服密钥');
      return;
    }
    ticketAbortRef.current?.abort();
    claimAbortRef.current?.abort();
    const controller = new AbortController();
    const targetTab = activeTab;
    if (targetTab === 'claims') {
      claimAbortRef.current = controller;
      setLoadingClaims(true);
      setClaimsError(null);
    } else {
      ticketAbortRef.current = controller;
      setLoadingTickets(true);
      setTicketsError(null);
    }
    setGateError(null);
    try {
      if (targetTab === 'claims') {
        const result = await listAgentClaimsPage(
          trimmed,
          { page: 1, page_size: DEFAULT_PAGE_SIZE },
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        saveAgentKey(trimmed);
        setAgentKey(trimmed);
        setClaims(result.items);
        setClaimTotal(result.total);
        setClaimPage(1);
        setClaimsLoaded(true);
      } else {
        const result = await listAgentTicketsPage(
          trimmed,
          { page: 1, page_size: DEFAULT_PAGE_SIZE },
          undefined,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        saveAgentKey(trimmed);
        setAgentKey(trimmed);
        setTickets(result.items);
        setTicketTotal(result.total);
        setTicketPage(1);
        setTicketsLoaded(true);
      }
      setKeyInput(trimmed);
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
      if (targetTab === 'claims' && claimAbortRef.current === controller) {
        claimAbortRef.current = null;
        setLoadingClaims(false);
      }
      if (targetTab === 'tickets' && ticketAbortRef.current === controller) {
        ticketAbortRef.current = null;
        setLoadingTickets(false);
      }
    }
  }

  function leaveWorkbench() {
    resetToGate(null);
  }

  function closeTicketDetail() {
    ticketEditor.close();
    setSelectedTicket(null);
    setSubmittingTicket(false);
  }

  function openTicketDetail(row: AgentTicket) {
    ticketEditor.open(row.id);
    setSubmittingTicket(false);
    setSelectedTicket(row);
    setTicketFormStatus(isAgentTicketStatus(row.status) ? row.status : 'open');
    setTicketFormNote(row.handler_note ?? '');
    setTicketFormError(null);
  }

  function closeClaimDetail() {
    claimEditor.close();
    setSelectedClaim(null);
    setSubmittingClaim(false);
  }

  function openClaimDetail(row: AgentClaim) {
    claimEditor.open(row.id);
    setSubmittingClaim(false);
    setSelectedClaim(row);
    const allowed = getAllowedClaimNextStatuses(row.status);
    const defaultNext =
      row.status === 'submitted' && allowed.includes('reviewing')
        ? 'reviewing'
        : isAgentClaimStatus(row.status)
          ? row.status
          : 'reviewing';
    setClaimFormStatus(defaultNext);
    setClaimFormAmount(
      row.approved_amount == null ? '' : String(row.approved_amount),
    );
    setClaimFormNote(row.review_note ?? '');
    setClaimFormError(null);
  }

  async function submitTicketUpdate() {
    if (!selectedTicket || !agentKey || submittingTicket) return;
    const edit = ticketEditor.capture();
    const error = validateAgentTicketUpdate(ticketFormStatus, ticketFormNote);
    if (error) {
      setTicketFormError(error);
      return;
    }
    setSubmittingTicket(true);
    setTicketFormError(null);
    try {
      const updated = await updateAgentTicket(agentKey, selectedTicket.id, {
        status: ticketFormStatus,
        expected_updated_at: selectedTicket.updated_at,
        handler_note: ticketFormNote.trim() || null,
      });
      if (!edit.sameList() || updated.id !== edit.id) return;
      setTickets((current) =>
        current.map((ticket) => (
          ticket.id === updated.id && ticket.updated_at === selectedTicket.updated_at ? updated : ticket
        )),
      );
      if (edit.isCurrent()) {
        setSelectedTicket(updated);
        setTicketFormNote(updated.handler_note ?? '');
      }
      if (ticketStatusFilter !== 'all' && updated.status !== ticketStatusFilter) {
        if (edit.isCurrent()) closeTicketDetail();
        await refreshTickets(agentKey, ticketPage, ticketStatusFilter, true);
      }
    } catch (reason) {
      if (!edit.isCurrent()) return;
      const { isGate, text } = gateErrorMessage(reason, '状态更新失败');
      if (isGate) {
        resetToGate(text);
      } else if (reason instanceof ApiError && reason.status === 409) {
        closeTicketDetail();
        const reload = refreshTickets(agentKey, ticketPage, ticketStatusFilter);
        const conflict = ticketEditor.capture();
        await reload;
        if (conflict.sameList() && !ticketEditor.capture().id) {
          setTicketsError((error) => error ?? '工单已更新，未覆盖其他客服的修改。请重新打开核对。');
        }
      } else {
        setTicketFormError(text);
      }
    } finally {
      if (edit.isCurrent()) setSubmittingTicket(false);
    }
  }

  async function submitClaimUpdate() {
    if (!selectedClaim || !agentKey || submittingClaim) return;
    const edit = claimEditor.capture();
    const validated = validateAgentClaimUpdate({
      currentStatus: selectedClaim.status,
      nextStatus: claimFormStatus,
      amountInput: claimFormStatus === 'approved' ? claimFormAmount : '',
      reviewNote: claimFormNote,
      approvedAmount: selectedClaim.approved_amount,
    });
    if (validated.error) {
      setClaimFormError(validated.error);
      return;
    }
    setSubmittingClaim(true);
    setClaimFormError(null);
    try {
      const updated = await updateAgentClaim(agentKey, selectedClaim.id, {
        status: claimFormStatus,
        expected_updated_at: selectedClaim.updated_at,
        approved_amount: validated.amount,
        review_note: validated.reviewNote,
      });
      if (!edit.sameList() || updated.id !== edit.id) return;
      setClaims((current) =>
        current.map((claim) => (
          claim.id === updated.id && claim.updated_at === selectedClaim.updated_at ? updated : claim
        )),
      );
      if (edit.isCurrent()) {
        setSelectedClaim(updated);
        setClaimFormAmount(updated.approved_amount == null ? '' : String(updated.approved_amount));
        setClaimFormNote(updated.review_note ?? '');
      }
      if (claimStatusFilter !== 'all' && updated.status !== claimStatusFilter) {
        if (edit.isCurrent()) closeClaimDetail();
        await refreshClaims(agentKey, claimPage, claimStatusFilter, true);
      }
    } catch (reason) {
      if (!edit.isCurrent()) return;
      const { isGate, text } = gateErrorMessage(reason, '理赔审核提交失败');
      if (isGate) {
        resetToGate(text);
      } else if (reason instanceof ApiError && reason.status === 409) {
        closeClaimDetail();
        const reload = refreshClaims(agentKey, claimPage, claimStatusFilter);
        const conflict = claimEditor.capture();
        await reload;
        if (conflict.sameList() && !claimEditor.capture().id) {
          setClaimsError((error) => error ?? '该案件状态或审核内容已变化，未提交本次修改。请重新打开案件核对。');
        }
      } else {
        setClaimFormError(text);
      }
    } finally {
      if (edit.isCurrent()) setSubmittingClaim(false);
    }
  }

  const ticketColumns: TableProps<AgentTicket>['columns'] = [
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
        <Button type="link" size="small" onClick={() => openTicketDetail(row)}>
          处理
        </Button>
      ),
    },
  ];

  const claimColumns: TableProps<AgentClaim>['columns'] = [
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
        <Button type="link" size="small" onClick={() => openClaimDetail(row)}>
          {row.status === 'paid' ? '查看' : '审核'}
        </Button>
      ),
    },
  ];

  const currentLoading = activeTab === 'claims' ? loadingClaims : loadingTickets;
  const claimNextStatuses = selectedClaim
    ? getAllowedClaimNextStatuses(selectedClaim.status)
    : [];
  const isClaimTerminal = selectedClaim?.status === 'paid';

  return (
    <div className="agent-page">
      <div className="agent-page__inner">
        <div className="agent-page__header">
          <div>
            <h1>安心保 · 客服与理赔工作台</h1>
            <p>独立密钥访问 · 人工服务工单处理与理赔案件审核</p>
          </div>
          <Space>
            {onBackHome ? (
              <Button icon={<ArrowLeftOutlined />} onClick={onBackHome}>
                返回商城
              </Button>
            ) : null}
            {agentKey ? (
              <>
                <Button
                  icon={<ReloadOutlined />}
                  loading={currentLoading}
                  onClick={() =>
                    void (activeTab === 'claims'
                      ? refreshClaims(agentKey, claimPage, claimStatusFilter)
                      : refreshTickets(agentKey, ticketPage, ticketStatusFilter))
                  }
                >
                  刷新
                </Button>
                <Button onClick={leaveWorkbench}>退出工作台</Button>
              </>
            ) : null}
          </Space>
        </div>

        {!agentKey ? (
          <Card
            className="agent-gate"
            title={
              <span>
                <SafetyCertificateOutlined /> 输入客服工作台密钥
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
              <Button
                type="primary"
                block
                loading={loadingTickets || loadingClaims}
                onClick={() => void enterWorkbench()}
              >
                进入工作台
              </Button>
              <Text type="secondary" style={{ fontSize: 12 }}>
                已预填默认演示密钥（对应根目录 .env 默认值）；若服务端自定义了 AGENT_TICKET_KEY 请手动替换。密钥仅保存在当前标签页（sessionStorage），关闭标签页即失效。
              </Text>
            </div>
          </Card>
        ) : (
          <Tabs
            activeKey={activeTab}
            onChange={(key) => handleTabChange(key as WorkbenchTab)}
            items={[
              {
                key: 'tickets',
                label: (
                  <span>
                    <CustomerServiceOutlined /> 人工工单处理 ({ticketTotal})
                  </span>
                ),
                children: (
                  <>
                    {ticketsError ? (
                      <Alert
                        type="error"
                        message={ticketsError}
                        showIcon
                        style={{ marginBottom: 12 }}
                      />
                    ) : null}
                    <div className="agent-toolbar">
                      <span>状态筛选：</span>
                      <Select<TicketStatusFilter>
                        value={ticketStatusFilter}
                        style={{ width: 200 }}
                        onChange={(value) => {
                          setTicketStatusFilter(value);
                          setTicketPage(1);
                          void refreshTickets(agentKey, 1, value);
                        }}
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
                      columns={ticketColumns}
                      dataSource={tickets}
                      loading={loadingTickets}
                      scroll={{ x: 1080 }}
                      pagination={{
                        current: ticketPage,
                        pageSize: DEFAULT_PAGE_SIZE,
                        total: ticketTotal,
                        position: ['bottomCenter'],
                        showSizeChanger: false,
                        hideOnSinglePage: false,
                        showTotal: (total) => `共 ${total} 条`,
                        onChange: (nextPage) => {
                          void refreshTickets(agentKey, nextPage, ticketStatusFilter);
                        },
                      }}
                      locale={{ emptyText: '暂无工单' }}
                    />
                  </>
                ),
              },
              {
                key: 'claims',
                label: (
                  <span>
                    <AuditOutlined /> 理赔审核工作台 ({claimTotal})
                  </span>
                ),
                children: (
                  <>
                    {claimsError ? (
                      <Alert
                        type="error"
                        message={claimsError}
                        showIcon
                        style={{ marginBottom: 12 }}
                      />
                    ) : null}
                    <div className="agent-toolbar">
                      <span>状态筛选：</span>
                      <Select<ClaimStatusFilter>
                        value={claimStatusFilter}
                        style={{ width: 200 }}
                        onChange={(value) => {
                          setClaimStatusFilter(value);
                          setClaimPage(1);
                          void refreshClaims(agentKey, 1, value);
                        }}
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
                      columns={claimColumns}
                      dataSource={claims}
                      loading={loadingClaims}
                      scroll={{ x: 1120 }}
                      pagination={{
                        current: claimPage,
                        pageSize: DEFAULT_PAGE_SIZE,
                        total: claimTotal,
                        position: ['bottomCenter'],
                        showSizeChanger: false,
                        hideOnSinglePage: false,
                        showTotal: (total) => `共 ${total} 条`,
                        onChange: (nextPage) => {
                          void refreshClaims(agentKey, nextPage, claimStatusFilter);
                        },
                      }}
                      locale={{ emptyText: '暂无理赔案件' }}
                    />
                  </>
                ),
              },
            ]}
          />
        )}
      </div>

      <Drawer
        open={selectedTicket !== null}
        title="工单处理"
        width={560}
        onClose={closeTicketDetail}
      >
        {selectedTicket ? (
          <div className="agent-detail">
            <dl>
              <div>
                <dt>工单编号</dt>
                <dd>{selectedTicket.id}</dd>
              </div>
              <div>
                <dt>用户 ID</dt>
                <dd>{selectedTicket.user_id}</dd>
              </div>
              <div>
                <dt>咨询类型</dt>
                <dd>{selectedTicket.category}</dd>
              </div>
              <div>
                <dt>当前状态</dt>
                <dd>{agentTicketStatusLabel(selectedTicket.status)}</dd>
              </div>
              <div>
                <dt>联系姓名</dt>
                <dd>{selectedTicket.contact_name ?? '—'}</dd>
              </div>
              <div>
                <dt>联系电话（完整）</dt>
                <dd>{selectedTicket.contact_phone ?? '—'}</dd>
              </div>
              <div>
                <dt>关联保单号（完整）</dt>
                <dd>{selectedTicket.policy_no ?? '—'}</dd>
              </div>
              <div>
                <dt>方便联系时间</dt>
                <dd>{selectedTicket.preferred_time ?? '—'}</dd>
              </div>
              <div className="agent-detail__wide">
                <dt>遇到的问题</dt>
                <dd>{selectedTicket.reason}</dd>
              </div>
              <div>
                <dt>创建时间</dt>
                <dd>{formatAgentTicketTime(selectedTicket.created_at)}</dd>
              </div>
              <div>
                <dt>最近处理时间</dt>
                <dd>{formatAgentTicketTime(selectedTicket.handled_at)}</dd>
              </div>
              <div className="agent-detail__wide">
                <dt>现有处理备注</dt>
                <dd>{selectedTicket.handler_note ?? '—'}</dd>
              </div>
            </dl>

            <div className="agent-detail__form">
              {ticketFormError ? <Alert type="error" message={ticketFormError} showIcon /> : null}
              <label>
                <span>处理状态</span>
                <Select<AgentTicketStatus>
                  disabled={submittingTicket}
                  value={ticketFormStatus}
                  style={{ width: '100%' }}
                  onChange={(value) => setTicketFormStatus(value)}
                  options={AGENT_TICKET_STATUS_OPTIONS.map((option) => ({
                    value: option.value,
                    label: option.label,
                  }))}
                />
              </label>
              <label>
                <span>处理备注 / 反馈内容</span>
                <Input.TextArea
                  disabled={submittingTicket}
                  value={ticketFormNote}
                  autoSize={{ minRows: 3, maxRows: 6 }}
                  maxLength={2000}
                  showCount
                  placeholder="记录联系结果；选择「未解决·向上反馈」时必须填写反馈内容"
                  onChange={(event) => setTicketFormNote(event.target.value)}
                />
              </label>
              <Button
                type="primary"
                loading={submittingTicket}
                onClick={() => void submitTicketUpdate()}
              >
                提交处理结果
              </Button>
            </div>
          </div>
        ) : null}
      </Drawer>

      <Drawer
        open={selectedClaim !== null}
        title="理赔案件审核"
        width={580}
        onClose={closeClaimDetail}
      >
        {selectedClaim ? (
          <div className="agent-detail">
            <dl>
              <div>
                <dt>理赔案件号</dt>
                <dd>{selectedClaim.claim_number ?? selectedClaim.id}</dd>
              </div>
              <div>
                <dt>当前状态</dt>
                <dd>
                  <Tag color={claimStatusColor(selectedClaim.status)}>
                    {claimStatusLabel(selectedClaim.status)}
                  </Tag>
                </dd>
              </div>
              <div>
                <dt>申请人</dt>
                <dd>
                  {selectedClaim.display_name || selectedClaim.username || '用户'} (ID:{' '}
                  {selectedClaim.user_id})
                </dd>
              </div>
              <div>
                <dt>关联保单号</dt>
                <dd>{selectedClaim.policy_number ?? '—'}</dd>
              </div>
              <div>
                <dt>承保产品</dt>
                <dd>{selectedClaim.product_name ?? '—'}</dd>
              </div>
              <div>
                <dt>承保公司 / 险种</dt>
                <dd>
                  {selectedClaim.insurer ?? '—'} · {formatCategoryLabel(selectedClaim.claim_type)}
                </dd>
              </div>
              <div>
                <dt>申请金额</dt>
                <dd>{selectedClaim.requested_amount == null ? '未记录' : formatMoney(selectedClaim.requested_amount)}</dd>
              </div>
              <div>
                <dt>核定金额</dt>
                <dd>{selectedClaim.approved_amount == null ? '—' : formatMoney(selectedClaim.approved_amount)}</dd>
              </div>
              {selectedClaim.incident_at && <div>
                <dt>出险时间</dt>
                <dd>{formatAgentTicketTime(selectedClaim.incident_at)}</dd>
              </div>}
              <div>
                <dt>报案时间</dt>
                <dd>{formatAgentTicketTime(selectedClaim.submitted_at)}</dd>
              </div>
              <div>
                <dt>最近审核时间</dt>
                <dd>{formatAgentTicketTime(selectedClaim.reviewed_at)}</dd>
              </div>
              <div className="agent-detail__wide">
                <dt>出险及理赔说明</dt>
                <dd>{selectedClaim.description ?? '—'}</dd>
              </div>
              <div className="agent-detail__wide">
                <dt>现有审核意见</dt>
                <dd>{selectedClaim.review_note ?? '—'}</dd>
              </div>
            </dl>

            {isClaimTerminal ? (
              <Alert
                type="success"
                showIcon
                message="该理赔案件已完成赔付（终态），不可再变更审核状态。"
              />
            ) : (
              <div className="agent-detail__form">
                {claimFormError ? <Alert type="error" message={claimFormError} showIcon /> : null}
                <label>
                  <span>审核结论 / 目标状态</span>
                  <Select<ClaimStatus>
                    disabled={submittingClaim}
                    value={claimFormStatus}
                    style={{ width: '100%' }}
                    onChange={(value) => {
                      setClaimFormStatus(value);
                      setClaimFormError(null);
                    }}
                    options={claimNextStatuses.map((status) => ({
                      value: status,
                      label: claimStatusLabel(status),
                    }))}
                  />
                </label>
                <label>
                  <span>核定 / 赔付金额（元）</span>
                  <Input
                    disabled={submittingClaim || claimFormStatus !== 'approved'}
                    value={claimFormStatus === 'paid' ? String(selectedClaim.approved_amount ?? '') :
                      claimFormStatus === 'approved' ? claimFormAmount : ''}
                    placeholder={claimFormStatus === 'paid' ? '沿用已核定金额' : '审核通过时必填，例如 1200.00'}
                    onChange={(event) => {
                      setClaimFormAmount(event.target.value);
                      setClaimFormError(null);
                    }}
                  />
                </label>
                <label>
                  <span>审核意见 / 驳回原因</span>
                  <Input.TextArea
                    disabled={submittingClaim}
                    value={claimFormNote}
                    autoSize={{ minRows: 3, maxRows: 6 }}
                    maxLength={2000}
                    showCount
                    placeholder="填写核赔说明或材料补充建议；选择「已驳回」时必填驳回原因"
                    onChange={(event) => {
                      setClaimFormNote(event.target.value);
                      setClaimFormError(null);
                    }}
                  />
                </label>
                <Button
                  type="primary"
                  loading={submittingClaim}
                  onClick={() => void submitClaimUpdate()}
                >
                  提交审核结果
                </Button>
              </div>
            )}
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}
