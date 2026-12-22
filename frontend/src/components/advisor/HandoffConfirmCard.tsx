import {
  CheckCircleOutlined,
  CustomerServiceOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { Alert, Button, Input, Select } from 'antd';
import { useMemo, useState } from 'react';

import {
  handoffCategoryOptions,
  normalizeHandoffDraftForm,
  validateHandoffDraftForm,
} from '../../advisorState';
import type { HandoffInterrupt, HandoffTicketDraft } from '../../types';

interface HandoffConfirmCardProps {
  interrupt: HandoffInterrupt;
  loading: boolean;
  onApprove: (payload: HandoffTicketDraft) => void;
  onDiscard: () => void;
}

export function HandoffConfirmCard({
  interrupt,
  loading,
  onApprove,
  onDiscard,
}: HandoffConfirmCardProps) {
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
