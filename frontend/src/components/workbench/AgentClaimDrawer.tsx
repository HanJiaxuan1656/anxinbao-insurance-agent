import { Alert, Button, Drawer, Input, Select, Tag } from 'antd';

import { getAllowedClaimNextStatuses } from '../../agentClaimState';
import { formatAgentTicketTime } from '../../agentTicketState';
import { formatCategoryLabel } from '../../categoryLabels';
import { claimStatusColor, claimStatusLabel, formatMoney } from '../../profileState';
import type { AgentAuditLogRecord, AgentClaim, ClaimStatus } from '../../types';
import { AgentAuditTrail } from './AgentAuditTrail';

interface AgentClaimDrawerProps {
  claim: AgentClaim | null;
  formStatus: ClaimStatus;
  formAmount: string;
  formNote: string;
  formError: string | null;
  submitting: boolean;
  auditLogs: AgentAuditLogRecord[];
  onClose: () => void;
  onStatusChange: (status: ClaimStatus) => void;
  onAmountChange: (amount: string) => void;
  onNoteChange: (note: string) => void;
  onSubmit: () => void;
}

export function AgentClaimDrawer({
  claim,
  formStatus,
  formAmount,
  formNote,
  formError,
  submitting,
  auditLogs,
  onClose,
  onStatusChange,
  onAmountChange,
  onNoteChange,
  onSubmit,
}: AgentClaimDrawerProps) {
  const claimNextStatuses = claim ? getAllowedClaimNextStatuses(claim.status) : [];
  const isClaimTerminal = claim?.status === 'paid';

  return (
    <Drawer
      open={claim !== null}
      title="理赔案件审核"
      width={580}
      onClose={onClose}
    >
      {claim ? (
        <div className="agent-detail">
          <dl>
            <div>
              <dt>理赔案件号</dt>
              <dd>{claim.claim_number ?? claim.id}</dd>
            </div>
            <div>
              <dt>当前状态</dt>
              <dd>
                <Tag color={claimStatusColor(claim.status)}>
                  {claimStatusLabel(claim.status)}
                </Tag>
              </dd>
            </div>
            <div>
              <dt>申请人</dt>
              <dd>
                {claim.display_name || claim.username || '用户'} (ID:{' '}
                {claim.user_id})
              </dd>
            </div>
            <div>
              <dt>关联保单号</dt>
              <dd>{claim.policy_number ?? '—'}</dd>
            </div>
            <div>
              <dt>承保产品</dt>
              <dd>{claim.product_name ?? '—'}</dd>
            </div>
            <div>
              <dt>承保公司 / 险种</dt>
              <dd>
                {claim.insurer ?? '—'} · {formatCategoryLabel(claim.claim_type)}
              </dd>
            </div>
            <div>
              <dt>申请金额</dt>
              <dd>{claim.requested_amount == null ? '未记录' : formatMoney(claim.requested_amount)}</dd>
            </div>
            <div>
              <dt>核定金额</dt>
              <dd>{claim.approved_amount == null ? '—' : formatMoney(claim.approved_amount)}</dd>
            </div>
            {claim.incident_at ? (
              <div>
                <dt>出险时间</dt>
                <dd>{formatAgentTicketTime(claim.incident_at)}</dd>
              </div>
            ) : null}
            <div>
              <dt>报案时间</dt>
              <dd>{formatAgentTicketTime(claim.submitted_at)}</dd>
            </div>
            <div>
              <dt>最近审核时间</dt>
              <dd>{formatAgentTicketTime(claim.reviewed_at)}</dd>
            </div>
            <div className="agent-detail__wide">
              <dt>出险及理赔说明</dt>
              <dd>{claim.description ?? '—'}</dd>
            </div>
            <div className="agent-detail__wide">
              <dt>现有审核意见</dt>
              <dd>{claim.review_note ?? '—'}</dd>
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
              {formError ? <Alert type="error" message={formError} showIcon /> : null}
              <label>
                <span>审核结论 / 目标状态</span>
                <Select<ClaimStatus>
                  disabled={submitting}
                  value={formStatus}
                  style={{ width: '100%' }}
                  onChange={onStatusChange}
                  options={claimNextStatuses.map((status) => ({
                    value: status,
                    label: claimStatusLabel(status),
                  }))}
                />
              </label>
              <label>
                <span>核定 / 赔付金额（元）</span>
                <Input
                  disabled={submitting || formStatus !== 'approved'}
                  value={
                    formStatus === 'paid'
                      ? String(claim.approved_amount ?? '')
                      : formStatus === 'approved'
                        ? formAmount
                        : ''
                  }
                  placeholder={formStatus === 'paid' ? '沿用已核定金额' : '审核通过时必填，例如 1200.00'}
                  onChange={(event) => onAmountChange(event.target.value)}
                />
              </label>
              <label>
                <span>审核意见 / 驳回原因</span>
                <Input.TextArea
                  disabled={submitting}
                  value={formNote}
                  autoSize={{ minRows: 3, maxRows: 6 }}
                  maxLength={2000}
                  showCount
                  placeholder="填写核赔说明或材料补充建议；选择「已驳回」时必填驳回原因"
                  onChange={(event) => onNoteChange(event.target.value)}
                />
              </label>
              <Button
                type="primary"
                loading={submitting}
                onClick={onSubmit}
              >
                提交审核结果
              </Button>
            </div>
          )}

          <AgentAuditTrail logs={auditLogs} />
        </div>
      ) : null}
    </Drawer>
  );
}
