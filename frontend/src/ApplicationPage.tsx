import {
  ArrowLeftOutlined,
  CheckCircleOutlined,
  FileTextOutlined,
  HeartOutlined,
  IdcardOutlined,
  PayCircleOutlined,
  SafetyCertificateOutlined,
} from '@ant-design/icons';
import { Alert, Button, Steps } from 'antd';
import { useEffect, useState } from 'react';

import { ApiError, getInsurancePlan, listProducts, markPlanItemInsured } from './api';
import { formatCategoryLabel } from './categoryLabels';
import type { AuthSession, Product } from './types';

interface ApplicationPageProps {
  session: AuthSession;
  onBack: () => void;
  onSessionExpired: () => void;
}

interface ApplicationItemSummary {
  productName: string;
  category?: string;
  insurer?: string;
  budget?: string | number | null;
  reason?: string | null;
}

const APPLICATION_STEPS = [
  { title: '保费试算', icon: <PayCircleOutlined /> },
  { title: '客户告知', icon: <FileTextOutlined /> },
  { title: '健康告知', icon: <HeartOutlined /> },
  { title: '保单信息', icon: <IdcardOutlined /> },
  { title: '确认支付', icon: <CheckCircleOutlined /> },
];

export function ApplicationPage({ session, onBack, onSessionExpired }: ApplicationPageProps) {
  const params = new URLSearchParams(window.location.search);
  const productId = params.get('product_id');
  const planId = params.get('plan_id');
  const itemId = params.get('item_id');
  const fromProfile = params.get('from') === 'profile';
  const [currentStep, setCurrentStep] = useState(0);
  const [paying, setPaying] = useState(false);
  const [paid, setPaid] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [summary, setSummary] = useState<ApplicationItemSummary | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    async function loadItemSummary() {
      if (!productId && !planId) return;
      try {
        const [products, planRaw] = await Promise.all([
          listProducts('all', controller.signal).catch(() => [] as Product[]),
          planId
            ? getInsurancePlan(session.accessToken, planId, controller.signal).catch(() => null)
            : Promise.resolve(null),
        ]);
        if (controller.signal.aborted) return;

        const product = products.find((p) => String(p.id) === String(productId));
        const planItems = extractPlanItems(planRaw);
        const planItem = planItems.find(
          (item) =>
            (itemId && String(item.id) === itemId) ||
            (productId && String(item.product_id) === productId),
        );

        if (product || planItem) {
          setSummary({
            productName: String(planItem?.product_name ?? product?.name ?? `产品 ${productId ?? ''}`),
            category: String(planItem?.category ?? product?.category ?? '') || undefined,
            insurer: product?.insurer,
            budget: (planItem?.annual_premium_budget as string | number | null | undefined) ?? product?.min_premium,
            reason: (planItem?.recommendation_reason as string | null | undefined) ?? product?.description,
          });
          if (String(planItem?.status ?? '').toLowerCase() === 'insured') {
            setPaid(true);
          }
        }
      } catch (reason) {
        if (reason instanceof DOMException && reason.name === 'AbortError') return;
        if (reason instanceof ApiError && reason.status === 401) {
          onSessionExpired();
        }
      }
    }
    void loadItemSummary();
    return () => controller.abort();
  }, [itemId, onSessionExpired, planId, productId, session.accessToken]);

  async function pay() {
    if (!planId || !itemId || paying || paid) return;
    setPaying(true);
    setError(null);
    try {
      await markPlanItemInsured(session.accessToken, planId, itemId);
      setPaid(true);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setError(reason instanceof Error ? reason.message : '支付失败，请稍后重试');
    } finally {
      setPaying(false);
    }
  }

  const isLastStep = currentStep === APPLICATION_STEPS.length - 1;

  return (
    <div className="application-page">
      <header className="advisor-header">
        <div className="brand">
          <span className="brand__mark"><SafetyCertificateOutlined /></span>
          <span><strong>安心保</strong><small>投保流程</small></span>
        </div>
        <div>
          <span>{session.user.displayName || session.user.username}</span>
          <Button icon={<ArrowLeftOutlined />} onClick={onBack}>
            {fromProfile ? '返回个人中心' : '返回顾问'}
          </Button>
        </div>
      </header>

      <main className="application-shell">
        <section className="application-header">
          <div>
            <span>当前产品{summary?.category ? ` · ${formatCategoryLabel(summary.category)}` : ''}</span>
            <h1>{summary?.productName ?? (productId ? `产品 ID：${productId}` : '未选择产品')}</h1>
            <p>
              {summary?.insurer ? `${summary.insurer}承保` : '投保以页面流程为主，顾问负责解释条款、填写项和注意事项。'}
              {summary?.budget ? ` · 年缴参考 ¥${summary.budget}` : ''}
            </p>
            {summary?.reason ? <p>{summary.reason}</p> : null}
          </div>
        </section>

        <section className="application-flow">
          <Steps current={paid ? APPLICATION_STEPS.length : currentStep} items={APPLICATION_STEPS} />
          {error ? <Alert showIcon type="error" message={error} /> : null}
          {paid ? (
            <Alert
              showIcon
              type="success"
              message="投保成功"
              description={
                fromProfile
                  ? '保单与订单已生成，返回个人中心后可查看最新方案、订单与保单状态。'
                  : '保单与订单已生成，返回智能顾问或前往个人中心可查看最新保障状态。'
              }
            />
          ) : (
            <div className="application-step-body">
              <h2>{APPLICATION_STEPS[currentStep].title}</h2>
              <p>演示版本暂不填写本步骤内容，点击按钮直接进入下一步。</p>
              {!planId || !itemId ? (
                <Alert
                  showIcon
                  type="warning"
                  message="缺少方案项信息"
                  description="当前入口没有携带 plan_id 或 item_id，无法在支付后更新投保状态。请从保险方案产品卡片进入投保流程。"
                />
              ) : null}
              <div className="application-actions">
                {currentStep > 0 ? (
                  <Button onClick={() => setCurrentStep((step) => step - 1)}>上一步</Button>
                ) : null}
                {isLastStep ? (
                  <Button
                    type="primary"
                    icon={<PayCircleOutlined />}
                    loading={paying}
                    disabled={!planId || !itemId}
                    onClick={() => void pay()}
                  >
                    支付
                  </Button>
                ) : (
                  <Button type="primary" onClick={() => setCurrentStep((step) => step + 1)}>
                    下一步
                  </Button>
                )}
              </div>
            </div>
          )}
        </section>
      </main>
    </div>
  );
}

function extractPlanItems(plan: unknown): Array<Record<string, unknown>> {
  if (!plan || typeof plan !== 'object') return [];
  const items = (plan as Record<string, unknown>).items;
  return Array.isArray(items)
    ? items.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    : [];
}
