import { Button, Empty, Spin, Tag } from 'antd';

import { formatCategoryLabel } from '../../categoryLabels';
import {
  formatDateOnly,
  formatInsuredProfileSummary,
  formatMoney,
  policyProfileLabel,
  policyStatusColor,
  policyStatusLabel,
  type ProfileTab,
} from '../../profileState';
import type { PolicyRecord } from '../../types';

interface PoliciesTabProps {
  loading: boolean;
  policies: PolicyRecord[];
  onSwitchTab: (tab: ProfileTab) => void;
  onOpenClaimModal: (policyId: string) => void;
  onSelectPolicy: (policy: PolicyRecord) => void;
}

export function PoliciesTab({
  loading,
  policies,
  onSwitchTab,
  onOpenClaimModal,
  onSelectPolicy,
}: PoliciesTabProps) {
  if (loading) {
    return (
      <div className="chat-loading">
        <Spin />
      </div>
    );
  }
  if (policies.length === 0) {
    return (
      <Empty description="暂无保单记录，可在「我的方案」完成投保后查看电子保单">
        <Button type="primary" onClick={() => onSwitchTab('plans')}>
          查看我的方案
        </Button>
      </Empty>
    );
  }
  return (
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
                  <Button size="small" onClick={() => onOpenClaimModal(policy.id)}>
                    {policy.status === 'expired' ? '补报理赔' : '申请理赔'}
                  </Button>
                ) : null}
                <Button
                  size="small"
                  type="primary"
                  ghost
                  onClick={() => onSelectPolicy(policy)}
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
              <p className="profile-card__desc">
                {policyProfileLabel(policy.policy_snapshot)}：{insuredSummary}
              </p>
            ) : null}
          </article>
        );
      })}
    </div>
  );
}
