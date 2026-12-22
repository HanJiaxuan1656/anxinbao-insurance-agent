import {
  ArrowLeftOutlined,
  AuditOutlined,
  CustomerServiceOutlined,
  FileProtectOutlined,
  PhoneOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SolutionOutlined,
  UserOutlined,
} from '@ant-design/icons';
import { Alert, Button, Pagination, Tabs } from 'antd';

import { DEFAULT_PAGE_SIZE } from './api';
import { ClaimsTab } from './components/profile/ClaimsTab';
import { OrdersTab } from './components/profile/OrdersTab';
import { PlansTab } from './components/profile/PlansTab';
import { PoliciesTab } from './components/profile/PoliciesTab';
import { ProfileDrawersAndModal } from './components/profile/ProfileDrawersAndModal';
import { TicketsTab } from './components/profile/TicketsTab';
import { useProfileAssets } from './hooks/useProfileAssets';
import type { ProfileTab } from './profileState';
import type { AuthSession } from './types';

interface ProfilePageProps {
  session: AuthSession;
  initialTab?: ProfileTab;
  onTabUrlChange?: (tab: ProfileTab) => void;
  onBackHome: () => void;
  onGoAdvisor: () => void;
  onSessionExpired: () => void;
  onApplyProduct: (target: { productId: string; planId: string; itemId: string }) => void;
}

export function ProfilePage({
  session,
  initialTab,
  onTabUrlChange,
  onBackHome,
  onGoAdvisor,
  onSessionExpired,
  onApplyProduct,
}: ProfilePageProps) {
  const assets = useProfileAssets(session.accessToken, onSessionExpired, {
    initialTab,
    onTabUrlChange,
  });
  const {
    activeTab,
    summary,
    policies,
    orders,
    plans,
    claims,
    tickets,
    claimPolicies,
    policyPicker,
    page,
    totals,
    loading,
    error,
    planError,
    deletingPlanId,
    orderActionError,
    payingOrderId,
    cancellingOrderId,
    selectedPolicy,
    setSelectedPolicy,
    selectedOrder,
    setSelectedOrder,
    claimModalOpen,
    setClaimModalOpen,
    claimPolicyId,
    setClaimPolicyId,
    claimAmount,
    setClaimAmount,
    claimDescription,
    setClaimDescription,
    incidentTime,
    setIncidentTime,
    claimFormError,
    setClaimFormError,
    submittingClaim,
    switchTab,
    changePage,
    refreshAll,
    handleDeletePlan,
    handlePayPendingOrder,
    handleCancelPendingOrder,
    openClaimModal,
    handleSubmitClaim,
  } = assets;

  const hasEligiblePolicies =
    claimPolicies.length > 0 || summary.active_policies_count > 0 || summary.policies_total > 0;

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
              onClick={() => void refreshAll()}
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
            <small>保障中 {summary.active_policies_count} 份</small>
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
            <small>跟进中 {summary.open_tickets_count} 件</small>
          </button>
        </section>

        {error ? (
          <Alert
            className="profile-alert"
            type="error"
            showIcon
            message="加载个人中心数据失败"
            description={error}
            action={<Button onClick={() => void refreshAll()}>重试</Button>}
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
                children: (
                  <PoliciesTab
                    loading={loading}
                    policies={policies}
                    onSwitchTab={switchTab}
                    onOpenClaimModal={(id) => void openClaimModal(id)}
                    onSelectPolicy={setSelectedPolicy}
                  />
                ),
              },
              {
                key: 'orders',
                label: (
                  <span>
                    <SolutionOutlined /> 我的订单 ({totals.orders})
                  </span>
                ),
                children: (
                  <OrdersTab
                    loading={loading}
                    orders={orders}
                    orderActionError={orderActionError}
                    payingOrderId={payingOrderId}
                    cancellingOrderId={cancellingOrderId}
                    onPayOrder={(id) => void handlePayPendingOrder(id)}
                    onCancelOrder={(id) => void handleCancelPendingOrder(id)}
                    onSelectOrder={setSelectedOrder}
                  />
                ),
              },
              {
                key: 'plans',
                label: (
                  <span>
                    <FileProtectOutlined /> 我的方案 ({totals.plans})
                  </span>
                ),
                children: (
                  <PlansTab
                    loading={loading}
                    plans={plans}
                    planError={planError}
                    deletingPlanId={deletingPlanId}
                    onGoAdvisor={onGoAdvisor}
                    onDeletePlan={(id) => void handleDeletePlan(id)}
                    onApplyProduct={onApplyProduct}
                  />
                ),
              },
              {
                key: 'claims',
                label: (
                  <span>
                    <AuditOutlined /> 理赔记录 ({totals.claims})
                  </span>
                ),
                children: (
                  <ClaimsTab
                    loading={loading}
                    claims={claims}
                    hasEligiblePolicies={hasEligiblePolicies}
                    onOpenClaimModal={() => void openClaimModal()}
                  />
                ),
              },
              {
                key: 'tickets',
                label: (
                  <span>
                    <PhoneOutlined /> 人工工单 ({totals.tickets})
                  </span>
                ),
                children: (
                  <TicketsTab loading={loading} tickets={tickets} onGoAdvisor={onGoAdvisor} />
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

      <ProfileDrawersAndModal
        selectedPolicy={selectedPolicy}
        onClosePolicy={() => setSelectedPolicy(null)}
        selectedOrder={selectedOrder}
        onCloseOrder={() => setSelectedOrder(null)}
        claimModalOpen={claimModalOpen}
        submittingClaim={submittingClaim}
        onCloseClaimModal={() => {
          if (!submittingClaim) setClaimModalOpen(false);
        }}
        onSubmitClaim={() => void handleSubmitClaim()}
        claimFormError={claimFormError}
        onClearClaimFormError={() => setClaimFormError(null)}
        claimPolicies={claimPolicies}
        policyPicker={policyPicker}
        claimPolicyId={claimPolicyId}
        onChangeClaimPolicyId={setClaimPolicyId}
        incidentTime={incidentTime}
        onChangeIncidentTime={setIncidentTime}
        claimAmount={claimAmount}
        onChangeClaimAmount={setClaimAmount}
        claimDescription={claimDescription}
        onChangeClaimDescription={setClaimDescription}
      />
    </div>
  );
}
