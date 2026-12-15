import {
  ArrowLeftOutlined,
  AuditOutlined,
  CustomerServiceOutlined,
  DeleteOutlined,
  FileProtectOutlined,
  PhoneOutlined,
  PlusOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  ShoppingCartOutlined,
  SolutionOutlined,
  UserOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Drawer,
  Empty,
  Input,
  Modal,
  Popconfirm,
  Select,
  Spin,
  Tabs,
  Tag,
  Tooltip,
  Pagination,
} from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
  canDeleteInsurancePlan,
  incidentPayload,
  getPlanDeleteDisabledReason,
  insurancePlanStatusColor,
  insurancePlanStatusLabel,
  normalizeInsurancePlanStatus,
} from './advisorState';
import {
  agentTicketStatusColor,
  agentTicketStatusLabel,
  formatAgentTicketTime,
} from './agentTicketState';
import {
  ApiError,
  cancelOrder,
  createClaim,
  DEFAULT_PAGE_SIZE,
  deleteInsurancePlan,
  listClaimsPage,
  listHumanTicketsPage,
  listInsurancePlansPage,
  listOrdersPage,
  listPolicies,
  listPoliciesPage,
  payOrder,
} from './api';
import { DEFAULT_PAGE } from './paginationState';
import { formatCategoryLabel } from './categoryLabels';
import {
  claimStatusColor,
  claimStatusLabel,
  extractInsuredProfileEntries,
  formatDateOnly,
  formatInsuredProfileSummary,
  formatMoney,
  formatPaymentFrequency,
  orderStatusColor,
  orderStatusLabel,
  parseProfileTab,
  policyStatusColor,
  policyStatusLabel,
  type ProfileTab,
  validateClaimDraft,
} from './profileState';
import type {
  AuthSession,
  ClaimRecord,
  HumanTicket,
  InsurancePlan,
  OrderRecord,
  PolicyRecord,
} from './types';

interface ProfilePageProps {
  session: AuthSession;
  onBackHome: () => void;
  onGoAdvisor: () => void;
  onSessionExpired: () => void;
  onApplyProduct: (target: { productId: string; planId: string; itemId: string }) => void;
}

export function ProfilePage({
  session,
  onBackHome,
  onGoAdvisor,
  onSessionExpired,
  onApplyProduct,
}: ProfilePageProps) {
  const [activeTab, setActiveTab] = useState<ProfileTab>(() =>
    parseProfileTab(window.location.search),
  );
  const [policies, setPolicies] = useState<PolicyRecord[]>([]);
  const [orders, setOrders] = useState<OrderRecord[]>([]);
  const [plans, setPlans] = useState<InsurancePlan[]>([]);
  const [claims, setClaims] = useState<ClaimRecord[]>([]);
  const [tickets, setTickets] = useState<HumanTicket[]>([]);
  const [policyOptionsSource, setPolicyOptionsSource] = useState<PolicyRecord[]>([]);
  const [page, setPage] = useState<Record<ProfileTab, number>>({
    policies: DEFAULT_PAGE,
    orders: DEFAULT_PAGE,
    plans: DEFAULT_PAGE,
    claims: DEFAULT_PAGE,
    tickets: DEFAULT_PAGE,
  });
  const [totals, setTotals] = useState<Record<ProfileTab, number>>({
    policies: 0,
    orders: 0,
    plans: 0,
    claims: 0,
    tickets: 0,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [deletingPlanId, setDeletingPlanId] = useState<string | null>(null);
  const [orderActionError, setOrderActionError] = useState<string | null>(null);
  const [payingOrderId, setPayingOrderId] = useState<string | null>(null);
  const [cancellingOrderId, setCancellingOrderId] = useState<string | null>(null);
  const [selectedPolicy, setSelectedPolicy] = useState<PolicyRecord | null>(null);
  const [selectedOrder, setSelectedOrder] = useState<OrderRecord | null>(null);
  const [claimModalOpen, setClaimModalOpen] = useState(false);
  const [claimPolicyId, setClaimPolicyId] = useState('');
  const [claimAmount, setClaimAmount] = useState('');
  const [claimDescription, setClaimDescription] = useState('');
  const [incidentTime, setIncidentTime] = useState('');
  const [claimFormError, setClaimFormError] = useState<string | null>(null);
  const [submittingClaim, setSubmittingClaim] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const accessToken = session.accessToken;

  const activePolicies = useMemo(
    () => policyOptionsSource.filter((policy) => policy.status.toLowerCase() === 'active'),
    [policyOptionsSource],
  );
  const claimPolicies = useMemo(() => [
    ...activePolicies,
    ...policyOptionsSource.filter((policy) => policy.status === 'expired' && policy.expires_at),
  ], [activePolicies, policyOptionsSource]);
  const openTicketsCount = useMemo(
    () =>
      tickets.filter((ticket) => {
        const s = ticket.status.toLowerCase();
        return s !== 'resolved' && s !== 'closed';
      }).length,
    [tickets],
  );

  const handleLoadError = useCallback(
    (reason: unknown, controller: AbortController) => {
      if (reason instanceof DOMException && reason.name === 'AbortError') return;
      if (controller.signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setError(reason instanceof Error ? reason.message : '个人中心数据加载失败');
    },
    [onSessionExpired],
  );

  const loadTab = useCallback(
    async (tab: ProfileTab, targetPage: number, controller: AbortController) => {
      const pagination = { page: targetPage, page_size: DEFAULT_PAGE_SIZE };
      switch (tab) {
        case 'policies': {
          const result = await listPoliciesPage(accessToken, pagination, controller.signal);
          if (!controller.signal.aborted) {
            setPolicies(result.items);
            setTotals((current) => ({ ...current, policies: result.total }));
          }
          break;
        }
        case 'orders': {
          const result = await listOrdersPage(accessToken, pagination, controller.signal);
          if (!controller.signal.aborted) {
            setOrders(result.items);
            setTotals((current) => ({ ...current, orders: result.total }));
          }
          break;
        }
        case 'plans': {
          const result = await listInsurancePlansPage(accessToken, pagination, controller.signal);
          if (!controller.signal.aborted) {
            setPlans(result.items);
            setTotals((current) => ({ ...current, plans: result.total }));
          }
          break;
        }
        case 'claims': {
          const result = await listClaimsPage(accessToken, pagination, controller.signal);
          if (!controller.signal.aborted) {
            setClaims(result.items);
            setTotals((current) => ({ ...current, claims: result.total }));
          }
          break;
        }
        case 'tickets': {
          const result = await listHumanTicketsPage(accessToken, pagination, controller.signal);
          if (!controller.signal.aborted) {
            setTickets(result.items);
            setTotals((current) => ({ ...current, tickets: result.total }));
          }
          break;
        }
      }
    },
    [accessToken],
  );

  const loadAllAssets = useCallback(async () => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    setPlanError(null);
    try {
      await Promise.all(
        (['policies', 'orders', 'plans', 'claims', 'tickets'] as ProfileTab[]).map((tab) =>
          loadTab(tab, 1, controller),
        ),
      );
      // 理赔保单下拉需要全量 active 保单，单独加载一次。
      try {
        const allPolicies = await listPolicies(accessToken, controller.signal);
        if (!controller.signal.aborted) setPolicyOptionsSource(allPolicies);
      } catch {
        // 下拉加载失败不阻断主流程，保留当前页数据即可。
      }
    } catch (reason) {
      handleLoadError(reason, controller);
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setLoading(false);
      }
    }
  }, [accessToken, loadTab, handleLoadError]);

  useEffect(() => {
    void loadAllAssets();
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, [loadAllAssets]);

  useEffect(() => {
    const syncTabFromUrl = () => setActiveTab(parseProfileTab(window.location.search));
    window.addEventListener('popstate', syncTabFromUrl);
    return () => window.removeEventListener('popstate', syncTabFromUrl);
  }, []);

  function switchTab(nextTab: ProfileTab) {
    setActiveTab(nextTab);
    const params = new URLSearchParams(window.location.search);
    params.set('tab', nextTab);
    window.history.replaceState({}, '', `${window.location.pathname}?${params.toString()}`);
  }

  function changePage(tab: ProfileTab, nextPage: number) {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setPage((current) => ({ ...current, [tab]: nextPage }));
    setLoading(true);
    void loadTab(tab, nextPage, controller)
      .catch((reason) => handleLoadError(reason, controller))
      .finally(() => {
        if (abortRef.current === controller) {
          abortRef.current = null;
          setLoading(false);
        }
      });
  }

  async function handleDeletePlan(planId: string) {
    if (deletingPlanId) return;
    setDeletingPlanId(planId);
    setPlanError(null);
    try {
      await deleteInsurancePlan(accessToken, planId);
      setPlans((current) => current.filter((plan) => plan.id !== planId));
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setPlanError(reason instanceof Error ? reason.message : '删除保险方案失败');
      void loadAllAssets();
    } finally {
      setDeletingPlanId((current) => (current === planId ? null : current));
    }
  }

  async function handlePayPendingOrder(orderId: string) {
    if (payingOrderId || cancellingOrderId) return;
    setPayingOrderId(orderId);
    setOrderActionError(null);
    try {
      const result = await payOrder(accessToken, orderId);
      setOrders((current) =>
        current.map((item) => (item.id === orderId ? result.order : item)),
      );
      if (selectedOrder?.id === orderId) {
        setSelectedOrder(result.order);
      }
      await loadAllAssets();
      switchTab('policies');
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setOrderActionError(reason instanceof Error ? reason.message : '订单支付失败');
    } finally {
      setPayingOrderId((current) => (current === orderId ? null : current));
    }
  }

  async function handleCancelPendingOrder(orderId: string) {
    if (payingOrderId || cancellingOrderId) return;
    setCancellingOrderId(orderId);
    setOrderActionError(null);
    try {
      const cancelled = await cancelOrder(accessToken, orderId);
      setOrders((current) =>
        current.map((item) => (item.id === orderId ? cancelled : item)),
      );
      if (selectedOrder?.id === orderId) {
        setSelectedOrder(cancelled);
      }
      const item = cancelled.items[0];
      const snapshot = cancelled.recommendation_snapshot;
      if (item?.plan_id || item?.plan_item_id || snapshot?.plan_id || snapshot?.plan_item_id) {
        changePage('plans', page.plans);
      }
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setOrderActionError(reason instanceof Error ? reason.message : '取消订单失败');
    } finally {
      setCancellingOrderId((current) => (current === orderId ? null : current));
    }
  }

  function openClaimModal(preferredPolicyId?: string) {
    const fallbackId = preferredPolicyId || claimPolicies[0]?.id || '';
    setClaimPolicyId(fallbackId);
    setClaimAmount('');
    setClaimDescription('');
    setIncidentTime('');
    setClaimFormError(null);
    setClaimModalOpen(true);
  }

  async function handleSubmitClaim() {
    if (submittingClaim) return;
    if (!incidentTime && claimPolicies.find((policy) => policy.id === claimPolicyId)?.status === 'expired') {
      setClaimFormError('补报已到期保单时，请填写保障期内的出险时间');
      return;
    }
    const validated = validateClaimDraft({
      policyId: claimPolicyId,
      amount: claimAmount,
      description: claimDescription,
    });
    if (validated.error) {
      setClaimFormError(validated.error);
      return;
    }

    setSubmittingClaim(true);
    setClaimFormError(null);
    try {
      const created = await createClaim(accessToken, {
        policy_id: claimPolicyId,
        incident_at: incidentPayload(incidentTime),
        amount: validated.amount,
        description: validated.description,
      });
      setClaims((current) => [created, ...current]);
      setClaimModalOpen(false);
      switchTab('claims');
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setClaimFormError(reason instanceof Error ? reason.message : '提交理赔申请失败');
    } finally {
      setSubmittingClaim(false);
    }
  }

  return (
    <div className="profile-page">
      <header className="advisor-header">
        <div className="brand">
          <span className="brand__mark"><SafetyCertificateOutlined /></span>
          <span><strong>安心保</strong><small>个人中心</small></span>
        </div>
        <div>
          <span>{session.user.displayName || session.user.username}</span>
          <Button icon={<CustomerServiceOutlined />} onClick={onGoAdvisor}>
            智能顾问
          </Button>
          <Button icon={<ArrowLeftOutlined />} onClick={onBackHome}>
            返回商城
          </Button>
        </div>
      </header>

      <main className="profile-shell">
        <section className="profile-hero">
          <div className="profile-hero__identity">
            <div className="profile-avatar">
              <UserOutlined />
            </div>
            <div>
              <h1>{session.user.displayName || session.user.username}</h1>
              <p>
                账号：{session.user.username} · 邮箱：{session.user.email}
              </p>
            </div>
          </div>
          <div className="profile-hero__actions">
            <Button
              icon={<ReloadOutlined />}
              loading={loading}
              onClick={() => void loadAllAssets()}
            >
              刷新数据
            </Button>
            <Button
              type="primary"
              icon={<CustomerServiceOutlined />}
              onClick={onGoAdvisor}
            >
              咨询顾问配方案
            </Button>
          </div>
        </section>

        <section className="profile-stats" aria-label="个人资产概览">
          <button
            type="button"
            className={activeTab === 'policies' ? 'profile-stat is-active' : 'profile-stat'}
            onClick={() => switchTab('policies')}
          >
            <span>我的保单</span>
            <strong>{totals.policies}</strong>
            <small>保障中 {activePolicies.length} 份</small>
          </button>
          <button
            type="button"
            className={activeTab === 'orders' ? 'profile-stat is-active' : 'profile-stat'}
            onClick={() => switchTab('orders')}
          >
            <span>我的订单</span>
            <strong>{totals.orders}</strong>
            <small>投保订单记录</small>
          </button>
          <button
            type="button"
            className={activeTab === 'plans' ? 'profile-stat is-active' : 'profile-stat'}
            onClick={() => switchTab('plans')}
          >
            <span>我的方案</span>
            <strong>{totals.plans}</strong>
            <small>顾问定制组合</small>
          </button>
          <button
            type="button"
            className={activeTab === 'claims' ? 'profile-stat is-active' : 'profile-stat'}
            onClick={() => switchTab('claims')}
          >
            <span>理赔记录</span>
            <strong>{totals.claims}</strong>
            <small>理赔案件与进度</small>
          </button>
          <button
            type="button"
            className={activeTab === 'tickets' ? 'profile-stat is-active' : 'profile-stat'}
            onClick={() => switchTab('tickets')}
          >
            <span>人工工单</span>
            <strong>{totals.tickets}</strong>
            <small>当前页跟进中 {openTicketsCount} 件</small>
          </button>
        </section>

        {error ? (
          <Alert
            className="profile-alert"
            type="error"
            showIcon
            message="加载个人中心数据失败"
            description={error}
            action={<Button onClick={() => void loadAllAssets()}>重试</Button>}
          />
        ) : null}

        <section className="profile-content">
          <Tabs
            activeKey={activeTab}
            onChange={(key) => switchTab(key as ProfileTab)}
            items={[
              {
                key: 'policies',
                label: (
                  <span>
                    <SafetyCertificateOutlined /> 我的保单 ({totals.policies})
                  </span>
                ),
                children: loading ? (
                  <div className="chat-loading"><Spin /></div>
                ) : policies.length === 0 ? (
                  <Empty description="暂无保单记录，可在「我的方案」完成投保后查看电子保单">
                    <Button type="primary" onClick={() => switchTab('plans')}>
                      查看我的方案
                    </Button>
                  </Empty>
                ) : (
                  <div className="profile-list">
                    {policies.map((policy) => {
                      const insuredSummary = formatInsuredProfileSummary(policy.policy_snapshot);
                      return (
                      <article className="profile-card" key={policy.id}>
                        <div className="profile-card__top">
                          <div>
                            <div className="profile-card__title">
                              <strong>{policy.product_name}</strong>
                              <Tag color={policyStatusColor(policy.status)}>
                                {policyStatusLabel(policy.status)}
                              </Tag>
                              <Tag>{formatCategoryLabel(policy.category)}</Tag>
                            </div>
                            <p className="profile-card__sub">
                              {policy.insurer} · 保单号：{policy.policy_number}
                            </p>
                          </div>
                          <div className="profile-card__ops">
                            {policy.status === 'active' || (policy.status === 'expired' && policy.expires_at) ? (
                              <Button
                                size="small"
                                onClick={() => openClaimModal(policy.id)}
                              >
                                {policy.status === 'expired' ? '补报理赔' : '申请理赔'}
                              </Button>
                            ) : null}
                            <Button
                              size="small"
                              type="primary"
                              ghost
                              onClick={() => setSelectedPolicy(policy)}
                            >
                              查看详情
                            </Button>
                          </div>
                        </div>
                        <dl className="profile-kv">
                          <div>
                            <dt>被保人</dt>
                            <dd>{policy.insured_name ?? '本人'}</dd>
                          </div>
                          <div>
                            <dt>年缴保费</dt>
                            <dd>{formatMoney(policy.premium_amount)}</dd>
                          </div>
                          <div>
                            <dt>基本保额</dt>
                            <dd>{formatMoney(policy.coverage_amount)}</dd>
                          </div>
                          <div>
                            <dt>保障期间</dt>
                            <dd>
                              {formatDateOnly(policy.effective_at)} 至{' '}
                              {policy.expires_at ? formatDateOnly(policy.expires_at) : '长期'}
                            </dd>
                          </div>
                        </dl>
                        {insuredSummary ? (
                          <p className="profile-card__desc">被保险人信息：{insuredSummary}</p>
                        ) : null}
                      </article>
                      );
                    })}
                  </div>
                ),
              },
              {
                key: 'orders',
                label: (
                  <span>
                    <SolutionOutlined /> 我的订单 ({totals.orders})
                  </span>
                ),
                children: loading ? (
                  <div className="chat-loading"><Spin /></div>
                ) : (
                  <>
                    {orderActionError ? (
                      <Alert
                        className="saved-plan-alert"
                        type="error"
                        showIcon
                        message={orderActionError}
                      />
                    ) : null}
                    {orders.length === 0 ? (
                      <Empty description="暂无订单记录，提交投保单并通过核保后将生成待支付订单" />
                    ) : (
                      <div className="profile-list">
                        {orders.map((order) => {
                          const isPendingPayment = order.status.toLowerCase() === 'pending_payment';
                          return (
                          <article className="profile-card" key={order.id}>
                            <div className="profile-card__top">
                              <div>
                                <div className="profile-card__title">
                                  <strong>订单号：{order.order_number}</strong>
                                  <Tag color={orderStatusColor(order.status)}>
                                    {orderStatusLabel(order.status)}
                                  </Tag>
                                </div>
                                <p className="profile-card__sub">
                                  下单时间：{formatAgentTicketTime(order.created_at)}
                                  {order.confirmation_id ? ` · 确认号：${order.confirmation_id}` : ''}
                                </p>
                              </div>
                              <div className="profile-card__ops">
                                {isPendingPayment ? (
                                  <>
                                    <Popconfirm
                                      title="取消待支付订单"
                                      description="确认取消这笔订单吗？取消后可重新试算与投保。"
                                      okText="确认取消"
                                      cancelText="暂不"
                                      onConfirm={() => void handleCancelPendingOrder(order.id)}
                                    >
                                      <Button
                                        size="small"
                                        loading={cancellingOrderId === order.id}
                                        disabled={payingOrderId === order.id}
                                      >
                                        取消订单
                                      </Button>
                                    </Popconfirm>
                                    <Button
                                      size="small"
                                      type="primary"
                                      loading={payingOrderId === order.id}
                                      disabled={cancellingOrderId === order.id}
                                      onClick={() => void handlePayPendingOrder(order.id)}
                                    >
                                      模拟支付
                                    </Button>
                                  </>
                                ) : null}
                                <Button
                                  size="small"
                                  type="primary"
                                  ghost
                                  onClick={() => setSelectedOrder(order)}
                                >
                                  查看详情
                                </Button>
                              </div>
                            </div>
                            <div className="profile-order-items">
                              {order.items.length > 0 ? (
                                order.items.map((item, idx) => (
                                  <div className="profile-order-item" key={`${order.id}-${idx}`}>
                                    <span>
                                      {String(item.product_name ?? `产品 #${item.product_id ?? idx + 1}`)}
                                      {item.insurer ? ` · ${String(item.insurer)}` : ''}
                                    </span>
                                    <strong>{formatMoney(item.premium_amount as string | number | null)}</strong>
                                  </div>
                                ))
                              ) : (
                                <span className="profile-muted">无商品明细</span>
                              )}
                            </div>
                            <div className="profile-card__footer">
                              <span>订单总保费</span>
                              <strong>{formatMoney(order.total_premium)}</strong>
                            </div>
                          </article>
                          );
                        })}
                      </div>
                    )}
                  </>
                ),
              },
              {
                key: 'plans',
                label: (
                  <span>
                    <FileProtectOutlined /> 我的方案 ({totals.plans})
                  </span>
                ),
                children: loading ? (
                  <div className="chat-loading"><Spin /></div>
                ) : (
                  <>
                    {planError ? (
                      <Alert
                        className="saved-plan-alert"
                        type="error"
                        showIcon
                        message={planError}
                      />
                    ) : null}
                    {plans.length === 0 ? (
                      <Empty description="暂无已保存的保险方案，可以在智能顾问对话中定制并保存">
                        <Button type="primary" onClick={onGoAdvisor}>
                          去咨询顾问
                        </Button>
                      </Empty>
                    ) : (
                      <div className="saved-plan-list">
                        {plans.map((plan) => {
                          const deletable = canDeleteInsurancePlan(plan);
                          const deleteDisabledReason = getPlanDeleteDisabledReason(plan);
                          return (
                            <div className="saved-plan-card" key={plan.id}>
                              <div className="saved-plan-card__top">
                                <div className="saved-plan-card__title">
                                  <strong>{plan.plan_name}</strong>
                                  <Tag color={insurancePlanStatusColor(plan.status)}>
                                    {insurancePlanStatusLabel(plan.status)}
                                  </Tag>
                                </div>
                                {deletable ? (
                                  <Popconfirm
                                    title="删除保险方案"
                                    description="确认删除该未投保方案吗？删除后无法恢复。"
                                    okText="删除"
                                    cancelText="取消"
                                    okButtonProps={{ danger: true }}
                                    onConfirm={() => void handleDeletePlan(plan.id)}
                                  >
                                    <Button
                                      type="text"
                                      danger
                                      size="small"
                                      icon={<DeleteOutlined />}
                                      loading={deletingPlanId === plan.id}
                                    >
                                      删除方案
                                    </Button>
                                  </Popconfirm>
                                ) : (
                                  <Tooltip title={deleteDisabledReason ?? '当前方案不可删除'}>
                                    <Button
                                      type="text"
                                      size="small"
                                      icon={<DeleteOutlined />}
                                      disabled
                                    >
                                      不可删除
                                    </Button>
                                  </Tooltip>
                                )}
                              </div>
                              <div className="saved-plan-card__meta">
                                <span>保存时间：{formatAgentTicketTime(plan.created_at)}</span>
                                <span>产品数：{plan.items.length} 款</span>
                                {plan.annual_premium_budget !== null &&
                                plan.annual_premium_budget !== undefined ? (
                                  <span>
                                    年缴参考：{formatMoney(plan.annual_premium_budget)} / 年
                                  </span>
                                ) : null}
                              </div>
                              {plan.summary ? (
                                <p className="saved-plan-card__summary">{plan.summary}</p>
                              ) : null}
                              <div className="saved-plan-items">
                                {plan.items.map((item) => {
                                  const status =
                                    normalizeInsurancePlanStatus(item.status) ?? 'uninsured';
                                  return (
                                    <div className="plan-item" key={item.id}>
                                      <div className="plan-item__top">
                                        <strong>{item.product_name}</strong>
                                        <span>{formatCategoryLabel(item.category)}</span>
                                      </div>
                                      {item.annual_premium_budget !== null &&
                                      item.annual_premium_budget !== undefined ? (
                                        <small>
                                          预算参考：{formatMoney(item.annual_premium_budget)} / 年
                                        </small>
                                      ) : null}
                                      {item.recommendation_reason ? (
                                        <p>{item.recommendation_reason}</p>
                                      ) : null}
                                      <div className="product-status-row">
                                        <span className={`product-status product-status--${status}`}>
                                          {insurancePlanStatusLabel(status)}
                                        </span>
                                        {status === 'insured' ? (
                                          <span className="product-status-note">已完成投保</span>
                                        ) : (
                                          <Button
                                            size="small"
                                            type={status === 'uninsured' ? 'primary' : 'default'}
                                            icon={<ShoppingCartOutlined />}
                                            onClick={() =>
                                              onApplyProduct({
                                                productId: String(item.product_id),
                                                planId: plan.id,
                                                itemId: item.id,
                                              })
                                            }
                                          >
                                            {status === 'uninsured' ? '去投保' : '继续投保'}
                                          </Button>
                                        )}
                                      </div>
                                    </div>
                                  );
                                })}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </>
                ),
              },
              {
                key: 'claims',
                label: (
                  <span>
                    <AuditOutlined /> 理赔记录 ({totals.claims})
                  </span>
                ),
                children: loading ? (
                  <div className="chat-loading"><Spin /></div>
                ) : (
                  <>
                    <div className="profile-claims-toolbar">
                      <span>
                        {claimPolicies.length > 0
                          ? '已到期保单可补报保障期内的事故，请填写实际出险时间。'
                          : '暂无保障中保单，投保成功后可在此发起理赔演示'}
                      </span>
                      <Button
                        type="primary"
                        icon={<PlusOutlined />}
                        disabled={claimPolicies.length === 0}
                        onClick={() => openClaimModal()}
                      >
                        申请理赔（演示）
                      </Button>
                    </div>
                    {claims.length === 0 ? (
                      <Empty description="暂无理赔记录" />
                    ) : (
                      <div className="profile-list">
                        {claims.map((claim) => (
                          <article className="profile-card" key={claim.id}>
                            <div className="profile-card__top">
                              <div>
                                <div className="profile-card__title">
                                  <strong>
                                    {claim.product_name ?? '保险理赔案件'}
                                  </strong>
                                  <Tag color={claimStatusColor(claim.status)}>
                                    {claimStatusLabel(claim.status)}
                                  </Tag>
                                  <Tag>{formatCategoryLabel(claim.claim_type)}</Tag>
                                </div>
                                <p className="profile-card__sub">
                                  案件号：{claim.claim_number ?? claim.id.slice(0, 8)}
                                  {claim.policy_number
                                    ? ` · 关联保单：${claim.policy_number}`
                                    : ''}
                                </p>
                              </div>
                              <strong className="profile-claim-amount">
                                {claim.amount !== null && claim.amount !== undefined
                                  ? formatMoney(claim.amount)
                                  : '金额待核定'}
                              </strong>
                            </div>
                            {claim.description ? (
                              <p className="profile-card__desc">{claim.description}</p>
                            ) : null}
                            <dl className="profile-kv">
                              <div>
                                <dt>承保公司</dt>
                                <dd>{claim.insurer ?? '—'}</dd>
                              </div>
                              {claim.incident_at && <div>
                                <dt>出险时间</dt>
                                <dd>{formatAgentTicketTime(claim.incident_at)}</dd>
                              </div>}
                              <div>
                                <dt>报案时间</dt>
                                <dd>{formatAgentTicketTime(claim.submitted_at)}</dd>
                              </div>
                              <div>
                                <dt>进度更新时间</dt>
                                <dd>{formatAgentTicketTime(claim.updated_at)}</dd>
                              </div>
                              {claim.reviewed_at ? (
                                <div>
                                  <dt>最近审核时间</dt>
                                  <dd>{formatAgentTicketTime(claim.reviewed_at)}</dd>
                                </div>
                              ) : null}
                              {claim.review_note ? (
                                <div className="profile-kv__wide">
                                  <dt>审核意见</dt>
                                  <dd>{claim.review_note}</dd>
                                </div>
                              ) : null}
                            </dl>
                          </article>
                        ))}
                      </div>
                    )}
                  </>
                ),
              },
              {
                key: 'tickets',
                label: (
                  <span>
                    <PhoneOutlined /> 人工工单 ({totals.tickets})
                  </span>
                ),
                children: loading ? (
                  <div className="chat-loading"><Spin /></div>
                ) : tickets.length === 0 ? (
                  <Empty description="暂无人工服务工单，需要人工协助时可在智能顾问对话中回复「转人工」">
                    <Button type="primary" onClick={onGoAdvisor}>
                      去联系客服顾问
                    </Button>
                  </Empty>
                ) : (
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
                ),
              },
            ]}
          />
          <div className="profile-pagination">
            <Pagination
              current={page[activeTab]}
              pageSize={DEFAULT_PAGE_SIZE}
              total={totals[activeTab]}
              showSizeChanger={false}
              showTotal={(total) => `共 ${total} 条`}
              onChange={(nextPage) => changePage(activeTab, nextPage)}
            />
          </div>
        </section>
      </main>

      <Drawer
        open={selectedPolicy !== null}
        title="保单详情"
        width={520}
        onClose={() => setSelectedPolicy(null)}
      >
        {selectedPolicy ? (
          <div className="profile-detail">
            <div className="profile-detail__head">
              <strong>{selectedPolicy.product_name}</strong>
              <Tag color={policyStatusColor(selectedPolicy.status)}>
                {policyStatusLabel(selectedPolicy.status)}
              </Tag>
            </div>
            <dl className="profile-kv">
              <div>
                <dt>保单号</dt>
                <dd>{selectedPolicy.policy_number}</dd>
              </div>
              <div>
                <dt>投保单号</dt>
                <dd>{selectedPolicy.application_no ?? '—'}</dd>
              </div>
              <div>
                <dt>承保公司</dt>
                <dd>{selectedPolicy.insurer}</dd>
              </div>
              <div>
                <dt>险种类型</dt>
                <dd>{formatCategoryLabel(selectedPolicy.category)}</dd>
              </div>
              <div>
                <dt>投保人</dt>
                <dd>{selectedPolicy.holder_name ?? '本人'}</dd>
              </div>
              <div>
                <dt>被保人</dt>
                <dd>{selectedPolicy.insured_name ?? '本人'}</dd>
              </div>
              <div>
                <dt>被保人证件号</dt>
                <dd>{selectedPolicy.insured_id_no_masked ?? '—'}</dd>
              </div>
              <div>
                <dt>联系电话</dt>
                <dd>{selectedPolicy.insured_phone ?? '—'}</dd>
              </div>
              <div>
                <dt>年缴保费</dt>
                <dd>{formatMoney(selectedPolicy.premium_amount)}</dd>
              </div>
              <div>
                <dt>基本保额</dt>
                <dd>{formatMoney(selectedPolicy.coverage_amount)}</dd>
              </div>
              <div>
                <dt>缴费方式</dt>
                <dd>{formatPaymentFrequency(selectedPolicy.payment_frequency)}</dd>
              </div>
              <div>
                <dt>生效日期</dt>
                <dd>{formatDateOnly(selectedPolicy.effective_at)}</dd>
              </div>
              <div>
                <dt>到期日期</dt>
                <dd>
                  {selectedPolicy.expires_at
                    ? formatDateOnly(selectedPolicy.expires_at)
                    : '长期有效'}
                </dd>
              </div>
              <div>
                <dt>出单时间</dt>
                <dd>{formatAgentTicketTime(selectedPolicy.issued_at)}</dd>
              </div>
              <div>
                <dt>受益人</dt>
                <dd>
                  {selectedPolicy.beneficiary
                    ? selectedPolicy.beneficiary.type === 'designated'
                      ? `${String(selectedPolicy.beneficiary.name ?? '指定受益人')}（${String(selectedPolicy.beneficiary.relation ?? '')} · ${String(selectedPolicy.beneficiary.ratio ?? 100)}%）`
                      : String(selectedPolicy.beneficiary.label ?? '法定受益人')
                    : '法定受益人'}
                </dd>
              </div>
            </dl>
            {(() => {
              const profileEntries = extractInsuredProfileEntries(selectedPolicy.policy_snapshot);
              if (profileEntries.length === 0) return null;
              return (
                <div className="profile-detail__block">
                  <h4>被保险人信息</h4>
                  <dl className="profile-kv">
                    {profileEntries.map((entry) => (
                      <div key={entry.key}>
                        <dt>{entry.label}</dt>
                        <dd>{entry.value}</dd>
                      </div>
                    ))}
                  </dl>
                </div>
              );
            })()}
            {Array.isArray(selectedPolicy.coverage_snapshot?.highlights) &&
            selectedPolicy.coverage_snapshot.highlights.length > 0 ? (
              <div className="profile-detail__block">
                <h4>保障要点</h4>
                <ul>
                  {(selectedPolicy.coverage_snapshot.highlights as unknown[]).map((item, idx) => (
                    <li key={idx}>{String(item)}</li>
                  ))}
                </ul>
              </div>
            ) : null}
            {typeof selectedPolicy.policy_snapshot?.recommendation_reason === 'string' &&
            selectedPolicy.policy_snapshot.recommendation_reason ? (
              <div className="profile-detail__block">
                <h4>方案推荐依据</h4>
                <p>{selectedPolicy.policy_snapshot.recommendation_reason}</p>
              </div>
            ) : null}
          </div>
        ) : null}
      </Drawer>

      <Drawer
        open={selectedOrder !== null}
        title="订单详情"
        width={520}
        onClose={() => setSelectedOrder(null)}
      >
        {selectedOrder ? (
          <div className="profile-detail">
            <div className="profile-detail__head">
              <strong>{selectedOrder.order_number}</strong>
              <Tag color={orderStatusColor(selectedOrder.status)}>
                {orderStatusLabel(selectedOrder.status)}
              </Tag>
            </div>
            <dl className="profile-kv">
              <div>
                <dt>确认标识</dt>
                <dd>{selectedOrder.confirmation_id ?? '—'}</dd>
              </div>
              <div>
                <dt>订单总保费</dt>
                <dd>{formatMoney(selectedOrder.total_premium)}</dd>
              </div>
              <div>
                <dt>下单时间</dt>
                <dd>{formatAgentTicketTime(selectedOrder.created_at)}</dd>
              </div>
              <div>
                <dt>更新时间</dt>
                <dd>{formatAgentTicketTime(selectedOrder.updated_at)}</dd>
              </div>
              {selectedOrder.quote_ids.length > 0 ? (
                <div className="profile-kv__wide">
                  <dt>关联试算单</dt>
                  <dd>{selectedOrder.quote_ids.join('、')}</dd>
                </div>
              ) : null}
            </dl>
            <div className="profile-detail__block">
              <h4>投保产品明细</h4>
              <div className="profile-order-items">
                {selectedOrder.items.map((item, idx) => (
                  <div className="profile-order-item" key={idx}>
                    <span>
                      {String(item.product_name ?? `产品 #${item.product_id ?? idx + 1}`)}
                      {item.insurer ? ` · ${String(item.insurer)}` : ''}
                    </span>
                    <strong>{formatMoney(item.premium_amount as string | number | null)}</strong>
                  </div>
                ))}
              </div>
            </div>
          </div>
        ) : null}
      </Drawer>

      <Modal
        open={claimModalOpen}
        title="申请理赔（演示）"
        okText="提交理赔申请"
        cancelText="取消"
        confirmLoading={submittingClaim}
        onOk={() => void handleSubmitClaim()}
        onCancel={() => setClaimModalOpen(false)}
      >
        <div className="profile-claim-form">
          {claimFormError ? <Alert type="error" showIcon message={claimFormError} /> : null}
          <label>
            <span>选择理赔保单</span>
            <Select
              value={claimPolicyId || undefined}
              placeholder="请选择保单"
              options={claimPolicies.map((policy) => ({
                value: policy.id,
                label: `${policy.product_name}（${policy.policy_number}）${policy.status === 'expired' ? ' 已到期·补报' : ''}`,
              }))}
              onChange={(value) => {
                setClaimPolicyId(value);
                setClaimFormError(null);
              }}
            />
          </label>
          <label>
            <span>出险时间（北京时间，补报必填）</span>
            <Input type="datetime-local" step={1} value={incidentTime} onChange={(event) => {
              setIncidentTime(event.target.value);
              setClaimFormError(null);
            }} />
          </label>
          <label>
            <span>申请理赔金额（元，可选）</span>
            <Input
              value={claimAmount}
              placeholder="例如：1200.00"
              onChange={(event) => {
                setClaimAmount(event.target.value);
                setClaimFormError(null);
              }}
            />
          </label>
          <label>
            <span>出险及理赔说明</span>
            <Input.TextArea
              value={claimDescription}
              autoSize={{ minRows: 3, maxRows: 5 }}
              maxLength={1000}
              showCount
              placeholder="请简述就诊医院、出险时间或理赔申请原因"
              onChange={(event) => {
                setClaimDescription(event.target.value);
                setClaimFormError(null);
              }}
            />
          </label>
        </div>
      </Modal>
    </div>
  );
}
