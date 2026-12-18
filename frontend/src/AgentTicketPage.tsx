import {
  ArrowLeftOutlined,
  AuditOutlined,
  CustomerServiceOutlined,
  ReloadOutlined,
} from '@ant-design/icons';
import { Button, Space, Tabs } from 'antd';

import { AgentClaimDrawer } from './components/workbench/AgentClaimDrawer';
import { AgentGateCard } from './components/workbench/AgentGateCard';
import { AgentTicketDrawer } from './components/workbench/AgentTicketDrawer';
import { ClaimsWorkbenchTab } from './components/workbench/ClaimsWorkbenchTab';
import { TicketsWorkbenchTab } from './components/workbench/TicketsWorkbenchTab';
import { useAgentWorkbench, type WorkbenchTab } from './hooks/useAgentWorkbench';

interface AgentTicketPageProps {
  initialTab?: WorkbenchTab;
  onBackHome?: () => void;
  onTabNavigate?: (nextTab: WorkbenchTab) => void;
}

export function AgentTicketPage({
  initialTab = 'tickets',
  onBackHome,
  onTabNavigate,
}: AgentTicketPageProps) {
  const wb = useAgentWorkbench({ initialTab, onTabNavigate });
  const currentLoading = wb.activeTab === 'claims' ? wb.loadingClaims : wb.loadingTickets;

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
            {wb.agentKey ? (
              <>
                <Button
                  icon={<ReloadOutlined />}
                  loading={currentLoading}
                  onClick={() =>
                    void (wb.activeTab === 'claims'
                      ? wb.refreshClaims(wb.agentKey, wb.claimPage, wb.claimStatusFilter)
                      : wb.refreshTickets(wb.agentKey, wb.ticketPage, wb.ticketStatusFilter))
                  }
                >
                  刷新
                </Button>
                <Button onClick={wb.leaveWorkbench}>退出工作台</Button>
              </>
            ) : null}
          </Space>
        </div>

        {!wb.agentKey ? (
          <AgentGateCard
            keyInput={wb.keyInput}
            gateError={wb.gateError}
            loading={wb.loadingTickets || wb.loadingClaims}
            onKeyInputChange={wb.setKeyInput}
            onEnter={() => void wb.enterWorkbench()}
          />
        ) : (
          <Tabs
            activeKey={wb.activeTab}
            onChange={(key) => wb.handleTabChange(key as WorkbenchTab)}
            items={[
              {
                key: 'tickets',
                label: (
                  <span>
                    <CustomerServiceOutlined /> 人工工单处理 ({wb.ticketTotal})
                  </span>
                ),
                children: (
                  <TicketsWorkbenchTab
                    tickets={wb.tickets}
                    ticketPage={wb.ticketPage}
                    ticketTotal={wb.ticketTotal}
                    loading={wb.loadingTickets}
                    error={wb.ticketsError}
                    statusFilter={wb.ticketStatusFilter}
                    onStatusFilterChange={(value) => {
                      wb.setTicketStatusFilter(value);
                      wb.setTicketPage(1);
                      void wb.refreshTickets(wb.agentKey, 1, value);
                    }}
                    onPageChange={(nextPage) => {
                      void wb.refreshTickets(wb.agentKey, nextPage, wb.ticketStatusFilter);
                    }}
                    onOpenDetail={wb.openTicketDetail}
                  />
                ),
              },
              {
                key: 'claims',
                label: (
                  <span>
                    <AuditOutlined /> 理赔审核工作台 ({wb.claimTotal})
                  </span>
                ),
                children: (
                  <ClaimsWorkbenchTab
                    claims={wb.claims}
                    claimPage={wb.claimPage}
                    claimTotal={wb.claimTotal}
                    loading={wb.loadingClaims}
                    error={wb.claimsError}
                    statusFilter={wb.claimStatusFilter}
                    onStatusFilterChange={(value) => {
                      wb.setClaimStatusFilter(value);
                      wb.setClaimPage(1);
                      void wb.refreshClaims(wb.agentKey, 1, value);
                    }}
                    onPageChange={(nextPage) => {
                      void wb.refreshClaims(wb.agentKey, nextPage, wb.claimStatusFilter);
                    }}
                    onOpenDetail={wb.openClaimDetail}
                  />
                ),
              },
            ]}
          />
        )}
      </div>

      <AgentTicketDrawer
        ticket={wb.selectedTicket}
        formStatus={wb.ticketFormStatus}
        formNote={wb.ticketFormNote}
        formError={wb.ticketFormError}
        submitting={wb.submittingTicket}
        auditLogs={wb.ticketAuditLogs}
        onClose={wb.closeTicketDetail}
        onStatusChange={wb.setTicketFormStatus}
        onNoteChange={wb.setTicketFormNote}
        onSubmit={() => void wb.submitTicketUpdate()}
      />

      <AgentClaimDrawer
        claim={wb.selectedClaim}
        formStatus={wb.claimFormStatus}
        formAmount={wb.claimFormAmount}
        formNote={wb.claimFormNote}
        formError={wb.claimFormError}
        submitting={wb.submittingClaim}
        auditLogs={wb.claimAuditLogs}
        onClose={wb.closeClaimDetail}
        onStatusChange={(value) => {
          wb.setClaimFormStatus(value);
          wb.setClaimFormError(null);
        }}
        onAmountChange={(value) => {
          wb.setClaimFormAmount(value);
          wb.setClaimFormError(null);
        }}
        onNoteChange={(value) => {
          wb.setClaimFormNote(value);
          wb.setClaimFormError(null);
        }}
        onSubmit={() => void wb.submitClaimUpdate()}
      />
    </div>
  );
}
