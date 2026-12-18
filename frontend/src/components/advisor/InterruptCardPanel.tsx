import {
  AuditOutlined,
  CheckCircleOutlined,
  CustomerServiceOutlined,
  EditOutlined,
  SafetyCertificateOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { Alert, Button, Input, Modal, Select } from 'antd';
import { useEffect, useMemo, useState } from 'react';

import {
  handoffCategoryOptions,
  isClaimInterrupt,
  isHandoffInterrupt,
  normalizeClaimDraftForm,
  normalizeHandoffDraftForm,
  validateClaimDraftForm,
  validateHandoffDraftForm,
  type ClaimDraftFormState,
} from '../../advisorState';
import { listPolicies } from '../../api';
import { formatCategoryLabel } from '../../categoryLabels';
import { PlanChangeCard } from '../../PlanChangeCard';
import type {
  ChatInterrupt,
  ClaimCreatePayload,
  ClaimInterrupt,
  HandoffInterrupt,
  HandoffTicketDraft,
  PlanInterrupt,
  PolicyRecord,
} from '../../types';
import {
  extractPlanItems,
  isAbortError,
  isUnauthorized,
  planIdOf,
  productIdOf,
  productPlanStatus,
  textOf,
  type ApplyProductTarget,
  type ProductPlanStatus,
} from './advisorFormatters';
import { ProductStatusAction } from './PlansDrawer';

function PlanSummary({ plan, itemCount }: { plan: unknown; itemCount: number }) {
  if (!plan || typeof plan !== 'object') return null;
  const record = plan as Record<string, unknown>;
  const name = record.name ?? record.plan_name ?? record.title;
  const summary = record.summary ?? record.budget_note ?? record.recommendation_reason;
  const budget = record.annual_premium_budget;
  if (!name && !summary && !budget && itemCount === 0) return null;
  return (
    <div className="plan-summary">
      <div>
        {name ? <strong>{textOf(name)}</strong> : null}
        {summary ? <p>{textOf(summary)}</p> : null}
      </div>
      <dl>
        <div>
          <dt>产品数</dt>
          <dd>{itemCount}</dd>
        </div>
        {budget ? (
          <div>
            <dt>预算参考</dt>
            <dd>¥{textOf(budget)} / 年</dd>
          </div>
        ) : null}
      </dl>
    </div>
  );
}

function HandoffConfirmCard({
  interrupt,
  loading,
  onApprove,
  onDiscard,
}: {
  interrupt: HandoffInterrupt;
  loading: boolean;
  onApprove: (payload: HandoffTicketDraft) => void;
  onDiscard: () => void;
}) {
  const [draft, setDraft] = useState<HandoffTicketDraft>(() =>
    normalizeHandoffDraftForm(interrupt.ticket),
  );
  const [formError, setFormError] = useState<string | null>(null);
  const categoryOptions = useMemo(
    () => handoffCategoryOptions(draft.category),
    [draft.category],
  );

  function update<K extends keyof HandoffTicketDraft>(
    field: K,
    value: HandoffTicketDraft[K],
  ) {
    setDraft((current) => ({ ...current, [field]: value }));
    setFormError(null);
  }

  function submit() {
    const normalized = normalizeHandoffDraftForm(draft);
    const errorText = validateHandoffDraftForm(normalized);
    if (errorText) {
      setFormError(errorText);
      return;
    }
    setDraft(normalized);
    onApprove(normalized);
  }

  return (
    <div className="plan-interrupt handoff-interrupt">
      <div className="plan-interrupt__header">
        <div>
          <span>人工服务确认</span>
          <h3>{interrupt.confirm_info}</h3>
        </div>
        <CustomerServiceOutlined />
      </div>
      <div className="handoff-form">
        {formError ? <Alert type="error" showIcon message={formError} /> : null}
        <label>
          <span>咨询类型</span>
          <Select
            value={draft.category}
            options={categoryOptions.map((category) => ({ value: category, label: category }))}
            onChange={(value) => update('category', value)}
          />
        </label>
        <label>
          <span>联系姓名</span>
          <Input
            value={draft.contact_name}
            maxLength={100}
            placeholder="请填写联系姓名"
            onChange={(event) => update('contact_name', event.target.value)}
          />
        </label>
        <label>
          <span>联系电话</span>
          <Input
            value={draft.contact_phone}
            maxLength={40}
            placeholder="6 至 20 位数字，可含 +-() 和空格"
            onChange={(event) => update('contact_phone', event.target.value)}
          />
        </label>
        <label>
          <span>关联保单号（可选）</span>
          <Input
            value={draft.policy_no ?? ''}
            maxLength={80}
            placeholder="如有保单号可一并提供"
            onChange={(event) => update('policy_no', event.target.value || null)}
          />
        </label>
        <label>
          <span>方便联系时间（可选）</span>
          <Input
            value={draft.preferred_time ?? ''}
            maxLength={100}
            placeholder="例如：工作日下午"
            onChange={(event) => update('preferred_time', event.target.value || null)}
          />
        </label>
        <label className="handoff-form__wide">
          <span>遇到的问题</span>
          <Input.TextArea
            value={draft.reason}
            autoSize={{ minRows: 2, maxRows: 5 }}
            maxLength={2000}
            showCount
            placeholder="请描述您遇到的具体问题或诉求"
            onChange={(event) => update('reason', event.target.value)}
          />
        </label>
      </div>
      <div className="plan-actions">
        <Button
          type="primary"
          icon={<CheckCircleOutlined />}
          loading={loading}
          disabled={!interrupt.action.includes('approve')}
          onClick={submit}
        >
          确认提交工单
        </Button>
        <Button
          danger
          icon={<StopOutlined />}
          disabled={loading || !interrupt.action.includes('discard')}
          onClick={onDiscard}
        >
          暂不提交
        </Button>
      </div>
    </div>
  );
}

function ClaimConfirmCard({
  accessToken,
  interrupt,
  loading,
  onSessionExpired,
  onApprove,
  onDiscard,
}: {
  accessToken: string;
  interrupt: ClaimInterrupt;
  loading: boolean;
  onSessionExpired: () => void;
  onApprove: (payload: ClaimCreatePayload) => void;
  onDiscard: () => void;
}) {
  const [form, setForm] = useState<ClaimDraftFormState>(() =>
    normalizeClaimDraftForm(interrupt.claim),
  );
  const [policies, setPolicies] = useState<PolicyRecord[]>([]);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    listPolicies(accessToken, controller.signal)
      .then((loaded) => {
        if (!controller.signal.aborted) {
          setPolicies(
            loaded.filter((item) => item.status === 'active' || (item.status === 'expired' && item.expires_at)),
          );
        }
      })
      .catch((reason) => {
        if (isAbortError(reason) || controller.signal.aborted) return;
        if (isUnauthorized(reason)) onSessionExpired();
      });
    return () => controller.abort();
  }, [accessToken, onSessionExpired]);

  const policyOptions = useMemo(() => {
    const options = policies.map((policy) => ({
      value: policy.id,
      label: `${policy.product_name}（${policy.policy_number}）${policy.status === 'expired' ? ' 已到期·补报' : ''}`,
    }));
    const currentId = form.policy_id.trim();
    if (currentId && !options.some((opt) => opt.value === currentId)) {
      const draftLabel = interrupt.claim.product_name
        ? `${interrupt.claim.product_name}（${interrupt.claim.policy_number ?? currentId.slice(0, 8)}）`
        : currentId;
      options.unshift({ value: currentId, label: draftLabel });
    }
    return options;
  }, [form.policy_id, interrupt.claim.policy_number, interrupt.claim.product_name, policies]);

  const selectedPolicy = useMemo(
    () => policies.find((item) => item.id === form.policy_id),
    [form.policy_id, policies],
  );

  function submit() {
    if (selectedPolicy?.status === 'expired' && !form.incident_at) {
      setFormError('补报已到期保单时，请填写保障期内的出险时间');
      return;
    }
    const validated = validateClaimDraftForm(form);
    if (validated.error || !validated.payload) {
      setFormError(validated.error ?? '请检查理赔申请信息');
      return;
    }
    onApprove(validated.payload);
  }

  return (
    <div className="plan-interrupt handoff-interrupt">
      <div className="plan-interrupt__header">
        <div>
          <span>理赔申请确认</span>
          <h3>{interrupt.confirm_info}</h3>
        </div>
        <AuditOutlined />
      </div>
      <div className="handoff-form">
        {formError ? <Alert type="error" showIcon message={formError} /> : null}
        <label className="handoff-form__wide">
          <span>关联保单</span>
          <Select
            value={form.policy_id || undefined}
            placeholder="请选择理赔保单"
            options={policyOptions}
            onChange={(value) => {
              setForm((current) => ({ ...current, policy_id: value }));
              setFormError(null);
            }}
          />
          {(selectedPolicy?.insurer ?? interrupt.claim.insurer) ? (
            <small className="claim-policy-meta">
              承保公司：{selectedPolicy?.insurer ?? interrupt.claim.insurer}
              {(selectedPolicy?.category ?? interrupt.claim.claim_type)
                ? ` · 险种：${formatCategoryLabel(selectedPolicy?.category ?? interrupt.claim.claim_type)}`
                : ''}
            </small>
          ) : null}
        </label>
        <label>
          <span>出险时间（北京时间，补报必填）</span>
          <Input
            type="datetime-local"
            step={1}
            value={form.incident_at ?? ''}
            onChange={(event) => {
              setForm((current) => ({ ...current, incident_at: event.target.value }));
              setFormError(null);
            }}
          />
        </label>
        <label>
          <span>申请理赔金额（元，可选）</span>
          <Input
            value={form.amount}
            placeholder="例如：1200.00，不确定可留空"
            onChange={(event) => {
              setForm((current) => ({ ...current, amount: event.target.value }));
              setFormError(null);
            }}
          />
        </label>
        <label className="handoff-form__wide">
          <span>出险及理赔说明</span>
          <Input.TextArea
            value={form.description}
            autoSize={{ minRows: 2, maxRows: 5 }}
            maxLength={1000}
            showCount
            placeholder="请简述就诊医院、出险时间、事故经过或理赔诉求"
            onChange={(event) => {
              setForm((current) => ({ ...current, description: event.target.value }));
              setFormError(null);
            }}
          />
        </label>
      </div>
      <div className="plan-actions">
        <Button
          type="primary"
          icon={<CheckCircleOutlined />}
          loading={loading}
          disabled={!interrupt.action.includes('approve')}
          onClick={submit}
        >
          确认提交理赔
        </Button>
        <Button
          danger
          icon={<StopOutlined />}
          disabled={loading || !interrupt.action.includes('discard')}
          onClick={onDiscard}
        >
          暂不提交
        </Button>
      </div>
    </div>
  );
}

function PlanInterruptCard({
  interrupt,
  loading,
  onApprove,
  onReject,
  onDiscard,
  onApplyProduct,
  planItemStatuses,
}: {
  interrupt: PlanInterrupt;
  loading: boolean;
  onApprove: () => void;
  onReject: () => void;
  onDiscard: () => void;
  onApplyProduct: (target: ApplyProductTarget) => void;
  planItemStatuses: Record<string, ProductPlanStatus>;
}) {
  if (interrupt.change) {
    return (
      <PlanChangeCard
        change={interrupt.change}
        title={interrupt.confirm_info}
        replacement={interrupt.plan}
        loading={loading}
        onApprove={onApprove}
        onDiscard={onDiscard}
      />
    );
  }
  const items = extractPlanItems(interrupt.plan);
  const planId = planIdOf(interrupt.plan);
  return (
    <div className="plan-interrupt">
      <div className="plan-interrupt__header">
        <div>
          <span>方案确认</span>
          <h3>{interrupt.confirm_info}</h3>
        </div>
        <SafetyCertificateOutlined />
      </div>
      <PlanSummary plan={interrupt.plan} itemCount={items.length} />
      {items.length ? (
        <div className="plan-items">
          {items.map((item, index) => {
            const status = productPlanStatus(item.status);
            const productId = productIdOf(item);
            const itemPlanId = textOf(item.plan_id).trim() || planId;
            const itemId = textOf(item.id).trim() || null;
            const displayStatus = itemId ? planItemStatuses[itemId] ?? status : status;
            return (
              <div className="plan-item" key={textOf(item.id ?? item.product_id ?? index)}>
                <div className="plan-item__top">
                  <strong>{textOf(item.name ?? item.product_name ?? `产品 ${index + 1}`)}</strong>
                  <span>{formatCategoryLabel(item.category ?? item.insurance_category)}</span>
                </div>
                {item.annual_premium_budget ? (
                  <small>预算参考：¥{textOf(item.annual_premium_budget)} / 年</small>
                ) : null}
                {item.recommendation_reason || item.reason ? (
                  <p>{textOf(item.recommendation_reason ?? item.reason)}</p>
                ) : null}
                {displayStatus ? (
                  <ProductStatusAction
                    productId={productId}
                    planId={itemPlanId}
                    itemId={itemId}
                    status={displayStatus}
                    onApplyProduct={onApplyProduct}
                  />
                ) : null}
              </div>
            );
          })}
        </div>
      ) : (
        <pre>{JSON.stringify(interrupt.plan, null, 2)}</pre>
      )}
      <div className="plan-actions">
        <Button
          type="primary"
          icon={<CheckCircleOutlined />}
          loading={loading}
          disabled={!interrupt.action.includes('approve')}
          onClick={onApprove}
        >
          确认保存方案
        </Button>
        <Button
          icon={<EditOutlined />}
          disabled={loading || !interrupt.action.includes('reject')}
          onClick={onReject}
        >
          继续调整
        </Button>
        <Button
          danger
          icon={<StopOutlined />}
          disabled={loading || !interrupt.action.includes('discard')}
          onClick={onDiscard}
        >
          暂不生成方案
        </Button>
      </div>
    </div>
  );
}

interface InterruptCardPanelProps {
  interrupt: ChatInterrupt;
  accessToken: string;
  sending: boolean;
  planItemStatuses: Record<string, ProductPlanStatus>;
  rejectReasonOpen: boolean;
  rejectReason: string;
  onChangeRejectReasonOpen: (open: boolean) => void;
  onChangeRejectReason: (reason: string) => void;
  onSubmitDecision: (
    action: 'approve' | 'reject' | 'discard',
    reason?: string,
    handoffPayload?: HandoffTicketDraft,
    claimPayload?: ClaimCreatePayload,
  ) => void;
  onSessionExpired: () => void;
  onApplyProduct: (target: ApplyProductTarget) => void;
}

export function InterruptCardPanel({
  interrupt,
  accessToken,
  sending,
  planItemStatuses,
  rejectReasonOpen,
  rejectReason,
  onChangeRejectReasonOpen,
  onChangeRejectReason,
  onSubmitDecision,
  onSessionExpired,
  onApplyProduct,
}: InterruptCardPanelProps) {
  return (
    <>
      {isHandoffInterrupt(interrupt) ? (
        <HandoffConfirmCard
          key={`handoff-${interrupt.draft_id ?? 'draft'}`}
          interrupt={interrupt}
          loading={sending}
          onApprove={(payload) => onSubmitDecision('approve', undefined, payload)}
          onDiscard={() => onSubmitDecision('discard')}
        />
      ) : isClaimInterrupt(interrupt) ? (
        <ClaimConfirmCard
          key={`claim-${interrupt.draft_id ?? 'draft'}`}
          accessToken={accessToken}
          interrupt={interrupt}
          loading={sending}
          onSessionExpired={onSessionExpired}
          onApprove={(payload) => onSubmitDecision('approve', undefined, undefined, payload)}
          onDiscard={() => onSubmitDecision('discard')}
        />
      ) : (
        <PlanInterruptCard
          interrupt={interrupt}
          loading={sending}
          onApprove={() => onSubmitDecision('approve')}
          onReject={() => {
            onChangeRejectReason('');
            onChangeRejectReasonOpen(true);
          }}
          onDiscard={() => onSubmitDecision('discard')}
          onApplyProduct={onApplyProduct}
          planItemStatuses={planItemStatuses}
        />
      )}
      <Modal
        open={rejectReasonOpen}
        title="继续调整方案"
        okText="提交"
        cancelText="返回"
        okButtonProps={{ disabled: !rejectReason.trim() }}
        onOk={() => {
          onChangeRejectReasonOpen(false);
          onSubmitDecision('reject', rejectReason);
        }}
        onCancel={() => onChangeRejectReasonOpen(false)}
      >
        <Input.TextArea
          value={rejectReason}
          autoSize={{ minRows: 3, maxRows: 5 }}
          maxLength={200}
          showCount
          placeholder="请填写调整方向，例如：预算降到 2000 元以内，或换成不含轻症责任的方案"
          onChange={(event) => onChangeRejectReason(event.target.value)}
        />
      </Modal>
    </>
  );
}
