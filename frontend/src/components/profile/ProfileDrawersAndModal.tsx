import { Alert, Button, Drawer, Input, Modal, Select, Tag } from 'antd';

import { formatAgentTicketTime } from '../../agentTicketState';
import { formatCategoryLabel } from '../../categoryLabels';
import {
  extractInsuredProfileEntries,
  formatDateOnly,
  formatMoney,
  formatPaymentFrequency,
  orderStatusColor,
  orderStatusLabel,
  policyProfileLabel,
  policyStatusColor,
  policyStatusLabel,
} from '../../profileState';
import type { OrderRecord, PolicyRecord } from '../../types';

interface ProfileDrawersAndModalProps {
  selectedPolicy: PolicyRecord | null;
  onClosePolicy: () => void;
  selectedOrder: OrderRecord | null;
  onCloseOrder: () => void;
  claimModalOpen: boolean;
  submittingClaim: boolean;
  onCloseClaimModal: () => void;
  onSubmitClaim: () => void;
  claimFormError: string | null;
  onClearClaimFormError: () => void;
  claimPolicies: PolicyRecord[];
  policyPicker: { loading: boolean; failed: boolean; more: boolean; load: () => Promise<void> };
  claimPolicyId: string;
  onChangeClaimPolicyId: (id: string) => void;
  incidentTime: string;
  onChangeIncidentTime: (value: string) => void;
  claimAmount: string;
  onChangeClaimAmount: (value: string) => void;
  claimDescription: string;
  onChangeClaimDescription: (value: string) => void;
}

export function ProfileDrawersAndModal({
  selectedPolicy,
  onClosePolicy,
  selectedOrder,
  onCloseOrder,
  claimModalOpen,
  submittingClaim,
  onCloseClaimModal,
  onSubmitClaim,
  claimFormError,
  onClearClaimFormError,
  claimPolicies,
  policyPicker,
  claimPolicyId,
  onChangeClaimPolicyId,
  incidentTime,
  onChangeIncidentTime,
  claimAmount,
  onChangeClaimAmount,
  claimDescription,
  onChangeClaimDescription,
}: ProfileDrawersAndModalProps) {
  return (
    <>
      <Drawer
        open={selectedPolicy !== null}
        title="保单详情"
        width={520}
        onClose={onClosePolicy}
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
                  <h4>{policyProfileLabel(selectedPolicy.policy_snapshot)}</h4>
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
        onClose={onCloseOrder}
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
        okButtonProps={{ disabled: !claimPolicies.some((p) => p.id === claimPolicyId) }}
        onOk={onSubmitClaim}
        cancelButtonProps={{ disabled: submittingClaim }}
        closable={!submittingClaim}
        onCancel={onCloseClaimModal}
      >
        <div className="profile-claim-form">
          {claimFormError ? <Alert type="error" showIcon message={claimFormError} /> : null}
          <label>
            <span>选择理赔保单</span>
            <Select
              value={claimPolicyId || undefined}
              loading={policyPicker.loading}
              placeholder="请选择保单"
              options={claimPolicies.map((policy) => ({
                value: policy.id,
                label: `${policy.product_name}（${policy.policy_number}）${policy.status === 'expired' ? ' 已到期·补报' : ''}`,
              }))}
              onChange={(value) => {
                onChangeClaimPolicyId(value);
                onClearClaimFormError();
              }}
            />
          </label>
          <label>
            {policyPicker.failed ? <Alert type="warning" message="保单加载失败"
              action={<Button onClick={policyPicker.load}>重试</Button>} /> :
              policyPicker.more ? <Button loading={policyPicker.loading} onClick={policyPicker.load}>加载更多保单</Button> :
              !policyPicker.loading && !claimPolicies.length ? <span>暂无可申请理赔的保单</span> : null}
          </label>
          <label>
            <span>出险时间（北京时间，补报必填）</span>
            <Input
              type="datetime-local"
              step={1}
              value={incidentTime}
              onChange={(event) => {
                onChangeIncidentTime(event.target.value);
                onClearClaimFormError();
              }}
            />
          </label>
          <label>
            <span>申请理赔金额（元，可选）</span>
            <Input
              value={claimAmount}
              placeholder="例如：1200.00"
              onChange={(event) => {
                onChangeClaimAmount(event.target.value);
                onClearClaimFormError();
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
                onChangeClaimDescription(event.target.value);
                onClearClaimFormError();
              }}
            />
          </label>
        </div>
      </Modal>
    </>
  );
}
