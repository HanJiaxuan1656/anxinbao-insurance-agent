import {
  AuditOutlined,
  CheckCircleOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { Alert, Button, Input, Select } from 'antd';
import { useEffect, useMemo, useState } from 'react';

import {
  normalizeClaimDraftForm,
  validateClaimDraftForm,
  type ClaimDraftFormState,
} from '../../advisorState';
import { DEFAULT_PAGE_SIZE, listPoliciesPage } from '../../api';
import { formatCategoryLabel } from '../../categoryLabels';
import { loadValidPage } from '../../paginationState';
import type { ClaimCreatePayload, ClaimInterrupt, PolicyRecord } from '../../types';
import { isAbortError, isUnauthorized } from './advisorFormatters';

interface ClaimConfirmCardProps {
  accessToken: string;
  interrupt: ClaimInterrupt;
  loading: boolean;
  onSessionExpired: () => void;
  onApprove: (payload: ClaimCreatePayload) => void;
  onDiscard: () => void;
}

export function ClaimConfirmCard({
  accessToken,
  interrupt,
  loading,
  onSessionExpired,
  onApprove,
  onDiscard,
}: ClaimConfirmCardProps) {
  const [form, setForm] = useState<ClaimDraftFormState>(() =>
    normalizeClaimDraftForm(interrupt.claim),
  );
  const [policies, setPolicies] = useState<PolicyRecord[]>([]);
  const [formError, setFormError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    loadValidPage(
      1,
      (page) => listPoliciesPage(accessToken, { page, page_size: Math.max(DEFAULT_PAGE_SIZE, 50) }, controller.signal),
      controller.signal,
    )
      .then((result) => {
        if (!controller.signal.aborted) {
          setPolicies(
            result.items.filter(
              (item) => item.status === 'active' || (item.status === 'expired' && item.expires_at),
            ),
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
