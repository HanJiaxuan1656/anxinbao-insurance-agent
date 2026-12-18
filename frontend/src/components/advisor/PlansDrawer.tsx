import { DeleteOutlined, ReloadOutlined, ShoppingCartOutlined } from '@ant-design/icons';
import { Alert, Button, Drawer, Empty, Popconfirm, Spin, Tag, Tooltip } from 'antd';

import {
  canDeleteInsurancePlan,
  getPlanDeleteDisabledReason,
  insurancePlanStatusColor,
  insurancePlanStatusLabel,
} from '../../advisorState';
import { formatCategoryLabel } from '../../categoryLabels';
import type { InsurancePlan } from '../../types';
import {
  formatThreadTime,
  PRODUCT_STATUS_LABELS,
  productPlanStatus,
  textOf,
  type ApplyProductTarget,
  type ProductPlanStatus,
} from './advisorFormatters';

export function ProductStatusAction({
  productId,
  planId,
  itemId,
  status,
  onApplyProduct,
}: {
  productId: string | null;
  planId: string | null;
  itemId: string | null;
  status: ProductPlanStatus;
  onApplyProduct: (target: ApplyProductTarget) => void;
}) {
  const canApply = status !== 'insured' && productId !== null && planId !== null && itemId !== null;
  return (
    <div className="product-status-row">
      <span className={`product-status product-status--${status}`}>
        {PRODUCT_STATUS_LABELS[status]}
      </span>
      {status === 'insured' ? (
        <span className="product-status-note">已完成投保</span>
      ) : (
        <Button
          size="small"
          type={status === 'uninsured' ? 'primary' : 'default'}
          icon={<ShoppingCartOutlined />}
          disabled={!canApply}
          onClick={() => {
            if (productId && planId && itemId) onApplyProduct({ productId, planId, itemId });
          }}
        >
          {status === 'uninsured' ? '去投保' : '继续投保'}
        </Button>
      )}
    </div>
  );
}

interface PlansDrawerProps {
  open: boolean;
  loading: boolean;
  error: string | null;
  plans: InsurancePlan[];
  deletingPlanId: string | null;
  onClose: () => void;
  onRefresh: () => void;
  onDeletePlan: (planId: string) => void;
  onApplyProduct: (target: ApplyProductTarget) => void;
}

export function PlansDrawer({
  open,
  loading,
  error,
  plans,
  deletingPlanId,
  onClose,
  onRefresh,
  onDeletePlan,
  onApplyProduct,
}: PlansDrawerProps) {
  return (
    <Drawer
      open={open}
      title="我的保险方案"
      width={560}
      onClose={onClose}
      extra={
        <Button
          type="text"
          icon={<ReloadOutlined />}
          aria-label="刷新方案"
          onClick={onRefresh}
        />
      }
    >
      {loading ? (
        <div className="chat-loading">
          <Spin />
        </div>
      ) : null}
      {error ? (
        <Alert className="saved-plan-alert" type="error" showIcon message={error} />
      ) : null}
      {!loading && !error && plans.length === 0 ? (
        <Empty description="暂无已保存的保险方案，可以在对话中让顾问为你配置并保存方案" />
      ) : null}
      <div className="saved-plan-list">
        {plans.map((plan) => {
          const deletable = canDeleteInsurancePlan(plan);
          const deleteDisabledReason = getPlanDeleteDisabledReason(plan);
          return (
            <div className="saved-plan-card" key={plan.id}>
              <div className="saved-plan-card__top">
                <div className="saved-plan-card__title">
                  <strong>{plan.plan_name}</strong>
                  <Tag color={insurancePlanStatusColor(plan.status)}>
                    {insurancePlanStatusLabel(plan.status)}
                  </Tag>
                </div>
                {deletable ? (
                  <Popconfirm
                    title="删除保险方案"
                    description="确认删除该未投保方案吗？删除后无法恢复。"
                    okText="删除"
                    cancelText="取消"
                    okButtonProps={{ danger: true }}
                    onConfirm={() => onDeletePlan(plan.id)}
                  >
                    <Button
                      type="text"
                      danger
                      size="small"
                      icon={<DeleteOutlined />}
                      loading={deletingPlanId === plan.id}
                    >
                      删除方案
                    </Button>
                  </Popconfirm>
                ) : (
                  <Tooltip title={deleteDisabledReason ?? '当前方案不可删除'}>
                    <Button type="text" size="small" icon={<DeleteOutlined />} disabled>
                      不可删除
                    </Button>
                  </Tooltip>
                )}
              </div>
              <div className="saved-plan-card__meta">
                <span>保存时间：{formatThreadTime(plan.created_at)}</span>
                <span>产品数：{plan.items.length} 款</span>
                {plan.annual_premium_budget !== null &&
                plan.annual_premium_budget !== undefined ? (
                  <span>年缴参考：¥{textOf(plan.annual_premium_budget)} / 年</span>
                ) : null}
              </div>
              {plan.summary ? (
                <p className="saved-plan-card__summary">{plan.summary}</p>
              ) : null}
              <div className="saved-plan-items">
                {plan.items.map((item) => (
                  <div className="plan-item" key={item.id}>
                    <div className="plan-item__top">
                      <strong>{item.product_name}</strong>
                      <span>{formatCategoryLabel(item.category)}</span>
                    </div>
                    {item.annual_premium_budget !== null &&
                    item.annual_premium_budget !== undefined ? (
                      <small>预算参考：¥{textOf(item.annual_premium_budget)} / 年</small>
                    ) : null}
                    {item.recommendation_reason ? <p>{item.recommendation_reason}</p> : null}
                    <ProductStatusAction
                      productId={String(item.product_id)}
                      planId={plan.id}
                      itemId={item.id}
                      status={productPlanStatus(item.status) ?? 'uninsured'}
                      onApplyProduct={onApplyProduct}
                    />
                  </div>
                ))}
              </div>
            </div>
          );
        })}
      </div>
    </Drawer>
  );
}
