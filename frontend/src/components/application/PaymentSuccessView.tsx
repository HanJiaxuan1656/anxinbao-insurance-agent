import { Alert, Button } from 'antd';

import { formatCoveragePeriod } from '../../applicationState';
import { formatQuoteCurrency } from '../../pricingState';
import { formatDateOnly } from '../../profileState';
import type { OrderPaymentResult } from '../../types';

interface PaymentSuccessViewProps {
  paymentResult: OrderPaymentResult | null;
  backLabel: string;
  onBack: () => void;
  onNavigate?: (path: string) => void;
}

export function PaymentSuccessView({
  paymentResult,
  backLabel,
  onBack,
  onNavigate,
}: PaymentSuccessViewProps) {
  return (
    <div className="application-step-body">
      <Alert
        showIcon
        type="success"
        message={paymentResult ? '投保成功，电子保单已签发' : '该方案产品已投保'}
        description={
          paymentResult
            ? `保单号：${paymentResult.policy.policy_number} · 订单号：${paymentResult.order.order_number} · 保障生效日期：${formatDateOnly(paymentResult.policy.effective_at)}`
            : '请前往个人中心查看已有的订单与保单记录。'
        }
      />
      {paymentResult ? (
        <dl className="application-confirm-grid">
          <div>
            <dt>承保产品</dt>
            <dd>{paymentResult.policy.product_name}</dd>
          </div>
          <div>
            <dt>投保单号</dt>
            <dd>{paymentResult.policy.application_no ?? '—'}</dd>
          </div>
          <div>
            <dt>被保人</dt>
            <dd>{paymentResult.policy.insured_name ?? '本人'}</dd>
          </div>
          <div>
            <dt>证件号（脱敏）</dt>
            <dd>{paymentResult.policy.insured_id_no_masked ?? '—'}</dd>
          </div>
          <div>
            <dt>年缴保费</dt>
            <dd>{formatQuoteCurrency(paymentResult.policy.premium_amount)}</dd>
          </div>
          <div>
            <dt>到期时间</dt>
            <dd>
              {paymentResult.policy.expires_at
                ? formatDateOnly(paymentResult.policy.expires_at)
                : formatCoveragePeriod(paymentResult.policy.coverage_snapshot?.coverage_period)}
            </dd>
          </div>
        </dl>
      ) : null}
      <div className="application-actions">
        <Button onClick={onBack}>{backLabel}</Button>
        {onNavigate ? (
          <Button type="primary" onClick={() => onNavigate('/profile?tab=policies')}>
            前往个人中心查看保单
          </Button>
        ) : null}
      </div>
    </div>
  );
}
