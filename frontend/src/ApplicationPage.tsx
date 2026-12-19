import {
  ArrowLeftOutlined,
  CheckCircleOutlined,
  CustomerServiceOutlined,
  FileTextOutlined,
  HeartOutlined,
  IdcardOutlined,
  PayCircleOutlined,
  SafetyCertificateOutlined,
} from '@ant-design/icons';
import { Alert, Button, Spin, Steps } from 'antd';

import { formatCategoryLabel } from './categoryLabels';
import { CheckoutSummaryStep } from './components/application/CheckoutSummaryStep';
import { DisclosureStep } from './components/application/DisclosureStep';
import { HealthDisclosureStep } from './components/application/HealthDisclosureStep';
import { PartyInfoStep } from './components/application/PartyInfoStep';
import { PaymentSuccessView } from './components/application/PaymentSuccessView';
import { APPLICATION_STEP_TITLES, useApplicationFlow } from './hooks/useApplicationFlow';
import { PricingCalculator } from './PricingCalculator';
import { formatQuoteCurrency } from './pricingState';
import type { AuthSession } from './types';

const APPLICATION_STEPS = [
  { title: APPLICATION_STEP_TITLES[0], icon: <PayCircleOutlined /> },
  { title: APPLICATION_STEP_TITLES[1], icon: <FileTextOutlined /> },
  { title: APPLICATION_STEP_TITLES[2], icon: <HeartOutlined /> },
  { title: APPLICATION_STEP_TITLES[3], icon: <IdcardOutlined /> },
  { title: APPLICATION_STEP_TITLES[4], icon: <CheckCircleOutlined /> },
];

interface ApplicationPageProps {
  session: AuthSession;
  onBack: () => void;
  onNavigate?: (path: string) => void;
  onManualReview: (prefill: string) => void;
  onSessionExpired: () => void;
}

export function ApplicationPage({
  session,
  onBack,
  onNavigate,
  onManualReview,
  onSessionExpired,
}: ApplicationPageProps) {
  const flow = useApplicationFlow({
    session,
    onManualReview,
    onSessionExpired,
  });

  const visibleSteps = flow.skipHealth
    ? APPLICATION_STEPS.filter((_, index) => index !== 2)
    : APPLICATION_STEPS;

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
            {flow.backLabel}
          </Button>
        </div>
      </header>

      <main className="application-shell">
        <section className="application-header">
          <div>
            <span>当前产品{flow.summary?.category ? ` · ${formatCategoryLabel(flow.summary.category)}` : ''}</span>
            <h1>{flow.summary?.productName ?? (flow.productId ? `产品 ID：${flow.productId}` : '未选择产品')}</h1>
            <p>
              {flow.summary?.insurer ? `${flow.summary.insurer}承保` : '按真实试算、告知与核保流程填写投保单。'}
              {flow.createdOrder
                ? ` · 订单年缴保费 ${formatQuoteCurrency(flow.createdOrder.total_premium)}`
                : flow.quote
                  ? ` · 当前试算年缴 ${formatQuoteCurrency(flow.quote.total_premium)}`
                  : flow.summary?.budget
                    ? ` · 年缴参考 ¥${flow.summary.budget}`
                    : ''}
            </p>
            {flow.summary?.reason ? <p>{flow.summary.reason}</p> : null}
          </div>
        </section>

        <section className="application-flow">
          <Steps current={flow.paid ? visibleSteps.length : flow.visibleStep} items={visibleSteps} />
          {flow.error ? (
            <Alert
              showIcon
              type="error"
              message={flow.error}
              action={
                flow.manualReviewRequired ? (
                  <Button
                    size="small"
                    type="primary"
                    icon={<CustomerServiceOutlined />}
                    onClick={flow.goManualUnderwriting}
                  >
                    转人工核保复议
                  </Button>
                ) : null
              }
            />
          ) : null}

          {flow.loadingPlan ? (
            <div className="chat-loading"><Spin /></div>
          ) : flow.planIssue ? (
            <Alert
              className="application-plan-issue"
              showIcon
              type="warning"
              message={flow.planIssue}
              action={<>
                <Button onClick={flow.retrySummary}>重试</Button>
                {onNavigate && <Button onClick={() => onNavigate('/profile?tab=orders')}>前往我的订单</Button>}
              </>}
            />
          ) : flow.paid ? (
            <PaymentSuccessView
              paymentResult={flow.paymentResult}
              backLabel={flow.backLabel}
              onBack={onBack}
              onNavigate={onNavigate}
            />
          ) : (
            <div className="application-step-body">
              <h2>{APPLICATION_STEPS[flow.currentStep].title}</h2>

              {flow.currentStep === 0 ? (
                flow.effectiveProductId && Number.isInteger(flow.effectiveProductId) && flow.effectiveProductId > 0 ? (
                  <PricingCalculator
                    accessToken={session.accessToken}
                    productId={flow.effectiveProductId}
                    insuredProfile={flow.insuredProfile}
                    quote={flow.quote}
                    onQuoteChange={flow.handleQuoteChange}
                    onNext={() => flow.setCurrentStep(1)}
                    onSessionExpired={onSessionExpired}
                  />
                ) : (
                  <Alert
                    showIcon
                    type="warning"
                    message="未指定有效产品"
                    description="请从产品首页或保险方案卡片进入投保流程后再进行保费试算。"
                  />
                )
              ) : null}

              {flow.currentStep === 1 ? (
                <DisclosureStep
                  accepted={flow.disclosuresAccepted}
                  onChange={(checked) => {
                    flow.setDisclosuresAccepted(checked);
                    flow.setError(null);
                  }}
                />
              ) : null}

              {flow.currentStep === 2 ? (
                <HealthDisclosureStep
                  healthAbnormal={flow.healthAbnormal}
                  abnormalItems={flow.abnormalItems}
                  healthNote={flow.healthNote}
                  onHealthAbnormalChange={(nextAbnormal) => {
                    flow.setHealthAbnormal(nextAbnormal);
                    if (!nextAbnormal) {
                      flow.setAbnormalItems([]);
                      flow.setHealthNote('');
                    }
                    flow.setError(null);
                    flow.setManualReviewRequired(false);
                  }}
                  onAbnormalItemsChange={flow.setAbnormalItems}
                  onHealthNoteChange={flow.setHealthNote}
                  onGoManualUnderwriting={flow.goManualUnderwriting}
                />
              ) : null}

              {flow.currentStep === 3 ? (
                <PartyInfoStep
                  partyForm={flow.partyForm}
                  quote={flow.quote}
                  needsManualBirthDate={flow.needsManualBirthDate}
                  quotedAge={flow.quotedAge}
                  idGender={flow.idGender}
                  requiresGender={flow.requiresGender}
                  parsedIdAge={flow.parsedIdAge}
                  idAgeMismatch={flow.idAgeMismatch}
                  onUpdatePartyForm={flow.updatePartyForm}
                />
              ) : null}

              {flow.currentStep === 4 && flow.createdOrder ? (
                <CheckoutSummaryStep order={flow.createdOrder} quote={flow.quote} />
              ) : null}

              {flow.currentStep > 0 ? (
                <div className="application-actions">
                  {flow.currentStep < 4 ? (
                    <Button
                      disabled={flow.submittingOrder}
                      onClick={() => {
                        flow.setError(null);
                        flow.setManualReviewRequired(false);
                        flow.setCurrentStep((step) => (flow.skipHealth && step === 3 ? 1 : step - 1));
                      }}
                    >
                      上一步
                    </Button>
                  ) : null}

                  {flow.currentStep === 1 ? (
                    <Button
                      type="primary"
                      disabled={!flow.disclosuresAccepted}
                      onClick={() => flow.setCurrentStep(flow.skipHealth ? 3 : 2)}
                    >
                      下一步
                    </Button>
                  ) : null}

                  {flow.currentStep === 2 ? (
                    <Button
                      type="primary"
                      disabled={flow.healthAbnormal !== false}
                      onClick={() => flow.setCurrentStep(3)}
                    >
                      下一步
                    </Button>
                  ) : null}

                  {flow.currentStep === 3 ? (
                    <Button
                      type="primary"
                      loading={flow.submittingOrder}
                      disabled={!flow.quote}
                      onClick={() => void flow.submitUnderwritingAndCreateOrder()}
                    >
                      提交核保并生成订单
                    </Button>
                  ) : null}

                  {flow.currentStep === 4 ? (
                    <>
                      <Button
                        loading={flow.cancelling}
                        disabled={flow.paying}
                        onClick={() => void flow.cancelAndEditOrder()}
                      >
                        {flow.quote ? '取消订单并返回修改' : '取消订单并重新试算'}
                      </Button>
                      <Button
                        type="primary"
                        icon={<PayCircleOutlined />}
                        loading={flow.paying}
                        disabled={!flow.createdOrder || flow.cancelling}
                        onClick={() => void flow.pay()}
                      >
                        确认模拟支付
                      </Button>
                    </>
                  ) : null}
                </div>
              ) : null}
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
