import { Alert } from 'antd';

import { formatCoveragePeriod } from '../../applicationState';
import { formatQuoteCurrency } from '../../pricingState';
import type { OrderRecord, PremiumQuote } from '../../types';

interface CheckoutSummaryStepProps {
  order: OrderRecord;
  quote: PremiumQuote | null;
}

export function CheckoutSummaryStep({ order, quote }: CheckoutSummaryStepProps) {
  const orderSnapshot = (order.recommendation_snapshot ?? {}) as Record<string, unknown>;
  const snapHolder = (orderSnapshot.holder ?? {}) as Record<string, unknown>;
  const snapInsured = (orderSnapshot.insured ?? {}) as Record<string, unknown>;
  const snapBeneficiary = (orderSnapshot.beneficiary ?? {}) as Record<string, unknown>;

  return (
    <div className="application-checkout-summary">
      <Alert
        showIcon
        type="info"
        message="核保已通过，待支付订单已生成"
        description="确认模拟支付后将签发电子保单，不会实际扣款。"
      />
      <dl className="application-confirm-grid">
        <div>
          <dt>订单编号</dt>
          <dd>{order.order_number}</dd>
        </div>
        <div>
          <dt>关联报价单</dt>
          <dd>{order.quote_ids[0] ?? quote?.id ?? '—'}</dd>
        </div>
        <div>
          <dt>投保人</dt>
          <dd>
            {String(snapHolder.name ?? '—')}
            {snapHolder.id_no_masked ? `（${String(snapHolder.id_no_masked)}）` : ''}
          </dd>
        </div>
        <div>
          <dt>被保人</dt>
          <dd>
            {String(snapInsured.name ?? '—')}
            {snapInsured.id_no_masked ? `（${String(snapInsured.id_no_masked)}）` : ''}
          </dd>
        </div>
        <div>
          <dt>受益人</dt>
          <dd>
            {snapBeneficiary.type === 'designated'
              ? `${String(snapBeneficiary.name ?? '')}（${String(snapBeneficiary.relation ?? '')} · ${String(snapBeneficiary.ratio ?? 100)}%）`
              : snapBeneficiary.type === 'legal' ? '法定受益人' : '待核对'}
          </dd>
        </div>
        <div>
          <dt>保障期限</dt>
          <dd>{formatCoveragePeriod(order.items[0]?.coverage_period)}</dd>
        </div>
        <div>
          <dt>应付年缴保费</dt>
          <dd className="application-checkout-price">
            {formatQuoteCurrency(order.total_premium)}
          </dd>
        </div>
      </dl>
    </div>
  );
}
