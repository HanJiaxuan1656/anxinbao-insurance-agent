import {
  CheckCircleOutlined,
  EditOutlined,
  SafetyCertificateOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { Button } from 'antd';

import { formatCategoryLabel } from '../../categoryLabels';
import { PlanChangeCard } from '../../PlanChangeCard';
import type { PlanInterrupt } from '../../types';
import {
  extractPlanItems,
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

interface PlanInterruptCardProps {
  interrupt: PlanInterrupt;
  loading: boolean;
  onApprove: () => void;
  onReject: () => void;
  onDiscard: () => void;
  onApplyProduct: (target: ApplyProductTarget) => void;
  planItemStatuses: Record<string, ProductPlanStatus>;
}

export function PlanInterruptCard({
  interrupt,
  loading,
  onApprove,
  onReject,
  onDiscard,
  onApplyProduct,
  planItemStatuses,
}: PlanInterruptCardProps) {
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
