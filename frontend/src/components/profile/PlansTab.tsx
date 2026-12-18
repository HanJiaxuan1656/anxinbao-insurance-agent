import { DeleteOutlined, ShoppingCartOutlined } from '@ant-design/icons';
import { Alert, Button, Empty, Popconfirm, Spin, Tag, Tooltip } from 'antd';

import {
  canDeleteInsurancePlan,
  getPlanDeleteDisabledReason,
  insurancePlanStatusColor,
  insurancePlanStatusLabel,
  normalizeInsurancePlanStatus,
} from '../../advisorState';
import { formatAgentTicketTime } from '../../agentTicketState';
import { formatCategoryLabel } from '../../categoryLabels';
import { formatMoney } from '../../profileState';
import type { InsurancePlan } from '../../types';

interface PlansTabProps {
  loading: boolean;
  plans: InsurancePlan[];
  planError: string | null;
  deletingPlanId: string | null;
  onGoAdvisor: () => void;
  onDeletePlan: (planId: string) => void;
  onApplyProduct: (target: { productId: string; planId: string; itemId: string }) => void;
}

export function PlansTab({
  loading,
  plans,
  planError,
  deletingPlanId,
  onGoAdvisor,
  onDeletePlan,
  onApplyProduct,
}: PlansTabProps) {
  if (loading) {
    return (
      <div className="chat-loading">
        <Spin />
      </div>
    );
  }
  return (
    <>
      {planError ? (
        <Alert className="saved-plan-alert" type="error" showIcon message={planError} />
      ) : null}
      {plans.length === 0 ? (
        <Empty description="暂无已保存的保险方案，可以在智能顾问对话中定制并保存">
          <Button type="primary" onClick={onGoAdvisor}>
            去咨询顾问
          </Button>
        </Empty>
      ) : (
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
                  <span>保存时间：{formatAgentTicketTime(plan.created_at)}</span>
                  <span>产品数：{plan.items.length} 款</span>
                  {plan.annual_premium_budget !== null &&
                  plan.annual_premium_budget !== undefined ? (
                    <span>年缴参考：{formatMoney(plan.annual_premium_budget)} / 年</span>
                  ) : null}
                </div>
                {plan.summary ? (
                  <p className="saved-plan-card__summary">{plan.summary}</p>
                ) : null}
                <div className="saved-plan-items">
                  {plan.items.map((item) => {
                    const status = normalizeInsurancePlanStatus(item.status) ?? 'uninsured';
                    return (
                      <div className="plan-item" key={item.id}>
                        <div className="plan-item__top">
                          <strong>{item.product_name}</strong>
                          <span>{formatCategoryLabel(item.category)}</span>
                        </div>
                        {item.annual_premium_budget !== null &&
                        item.annual_premium_budget !== undefined ? (
                          <small>预算参考：{formatMoney(item.annual_premium_budget)} / 年</small>
                        ) : null}
                        {item.recommendation_reason ? <p>{item.recommendation_reason}</p> : null}
                        <div className="product-status-row">
                          <span className={`product-status product-status--${status}`}>
                            {insurancePlanStatusLabel(status)}
                          </span>
                          {status === 'insured' ? (
                            <span className="product-status-note">已完成投保</span>
                          ) : (
                            <Button
                              size="small"
                              type={status === 'uninsured' ? 'primary' : 'default'}
                              icon={<ShoppingCartOutlined />}
                              onClick={() =>
                                onApplyProduct({
                                  productId: String(item.product_id),
                                  planId: plan.id,
                                  itemId: item.id,
                                })
                              }
                            >
                              {status === 'uninsured' ? '去投保' : '继续投保'}
                            </Button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </>
  );
}
