import { PlusOutlined } from '@ant-design/icons';
import { Button, Empty, Spin, Tag } from 'antd';

import { formatAgentTicketTime } from '../../agentTicketState';
import { formatCategoryLabel } from '../../categoryLabels';
import { claimStatusColor, claimStatusLabel, formatMoney } from '../../profileState';
import type { ClaimRecord } from '../../types';

interface ClaimsTabProps {
  loading: boolean;
  claims: ClaimRecord[];
  hasEligiblePolicies: boolean;
  onOpenClaimModal: () => void;
}

export function ClaimsTab({
  loading,
  claims,
  hasEligiblePolicies,
  onOpenClaimModal,
}: ClaimsTabProps) {
  if (loading) {
    return (
      <div className="chat-loading">
        <Spin />
      </div>
    );
  }
  return (
    <>
      <div className="profile-claims-toolbar">
        <span>
          {hasEligiblePolicies
            ? '已到期保单可补报保障期内的事故，请填写实际出险时间。'
            : '暂无保障中保单，投保成功后可在此发起理赔演示'}
        </span>
        <Button
          type="primary"
          icon={<PlusOutlined />}
          disabled={!hasEligiblePolicies}
          onClick={onOpenClaimModal}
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
                    <strong>{claim.product_name ?? '保险理赔案件'}</strong>
                    <Tag color={claimStatusColor(claim.status)}>
                      {claimStatusLabel(claim.status)}
                    </Tag>
                    <Tag>{formatCategoryLabel(claim.claim_type)}</Tag>
                  </div>
                  <p className="profile-card__sub">
                    案件号：{claim.claim_number ?? claim.id.slice(0, 8)}
                    {claim.policy_number ? ` · 关联保单：${claim.policy_number}` : ''}
                  </p>
                </div>
                <strong className="profile-claim-amount">
                  {claim.approved_amount != null
                    ? `核定 ${formatMoney(claim.approved_amount)}`
                    : claim.status === 'rejected'
                      ? '未获赔付'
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
                <div>
                  <dt>申请金额</dt>
                  <dd>
                    {claim.requested_amount == null ? '未记录' : formatMoney(claim.requested_amount)}
                  </dd>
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
  );
}
