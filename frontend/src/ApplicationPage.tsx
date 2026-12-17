import { makeClientRequestId } from './requestId';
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
import { Alert, Button, Checkbox, Input, Radio, Select, Spin, Steps, Tag } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';

import {
  ApiError,
  cancelOrder,
  createOrder,
  getInsurancePlan,
  getOrder,
  listProducts,
  payOrder,
} from './api';
import {
  buildManualUnderwritingPrefill,
  buildOrderCreatePayload,
  createInitialPartyForm,
  CUSTOMER_DISCLOSURES,
  formatCoveragePeriod,
  HEALTH_DISCLOSURE_QUESTIONS,
  isPendingPlanOrder,
  isStandardCnId18,
  parseAgeFromBirthDate,
  parseAgeFromIdNo,
  parseGenderFromIdNo,
  RELATION_OPTIONS,
  syncSelfInsuredFields,
  validateApplicationPartyForm,
  type ApplicationPartyForm,
} from './applicationState';
import { formatCategoryLabel } from './categoryLabels';
import { PricingCalculator } from './PricingCalculator';
import { formatQuoteCurrency } from './pricingState';
import { formatDateOnly } from './profileState';
import type {
  AuthSession,
  OrderPaymentResult,
  OrderRecord,
  PremiumQuote,
  Product,
} from './types';

interface ApplicationPageProps {
  session: AuthSession;
  onBack: () => void;
  onNavigate?: (path: string) => void;
  onManualReview: (prefill: string) => void;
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

export function ApplicationPage({
  session,
  onBack,
  onNavigate,
  onManualReview,
  onSessionExpired,
}: ApplicationPageProps) {
  const params = new URLSearchParams(window.location.search);
  const productId = params.get('product_id');
  const planId = params.get('plan_id');
  const itemId = params.get('item_id');
  const fromSource = params.get('from');
  const fromProfile = fromSource === 'profile';
  const fromHome = fromSource === 'home';

  const [currentStep, setCurrentStep] = useState(0);
  const [paying, setPaying] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [submittingOrder, setSubmittingOrder] = useState(false);
  const [paid, setPaid] = useState(false);
  const [loadingPlan, setLoadingPlan] = useState(Boolean(planId));
  const [planIssue, setPlanIssue] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [manualReviewRequired, setManualReviewRequired] = useState(false);
  const [summary, setSummary] = useState<ApplicationItemSummary | null>(null);
  const [insuredProfile, setInsuredProfile] = useState<Record<string, unknown> | null>(null);
  const [quote, setQuote] = useState<PremiumQuote | null>(null);

  const [disclosuresAccepted, setDisclosuresAccepted] = useState(false);
  const [healthAbnormal, setHealthAbnormal] = useState<boolean | null>(null);
  const [abnormalItems, setAbnormalItems] = useState<string[]>([]);
  const [healthNote, setHealthNote] = useState('');

  const [partyForm, setPartyForm] = useState<ApplicationPartyForm>(() =>
    createInitialPartyForm(session.user.displayName),
  );
  const [createdOrder, setCreatedOrder] = useState<OrderRecord | null>(null);
  const [paymentResult, setPaymentResult] = useState<OrderPaymentResult | null>(null);
  const clientRequestIdRef = useRef<string>(makeClientRequestId());

  useEffect(() => {
    const controller = new AbortController();
    async function loadItemSummary() {
      if (!productId && !planId) return;
      try {
        const [products, planRaw] = await Promise.all([
          listProducts('all', controller.signal).catch(() => [] as Product[]),
          planId
            ? getInsurancePlan(session.accessToken, planId, controller.signal)
            : Promise.resolve(null),
        ]);
        if (controller.signal.aborted) return;

        setInsuredProfile(planRaw?.insured_profile ?? null);
        const product = products.find((p) => String(p.id) === productId);
        const planItem = planRaw?.items.find(
          (item) => item.id === itemId && String(item.product_id) === productId,
        );
        if (planId && !planItem) {
          setPlanIssue('未找到匹配的方案明细，请返回方案列表确认。');
          return;
        }
        if (product || planItem) {
          setSummary({
            productName: String(planItem?.product_name ?? product?.name ?? `产品 ${productId ?? ''}`),
            category: String(planItem?.category ?? product?.category ?? '') || undefined,
            insurer: product?.insurer,
            budget: planItem?.annual_premium_budget ?? product?.min_premium,
            reason: planItem?.recommendation_reason ?? product?.description,
          });
        }
        if (planItem?.status === 'insured') {
          setPaid(true);
        } else if (planId && planItem?.status === 'applying') {
          if (!planItem.pending_order_id) {
            setPlanIssue('无法确认对应的待支付订单，请到“我的订单”核对。若订单已取消但方案仍显示投保中，请联系客服。');
            return;
          }
          const order = await getOrder(session.accessToken, planItem.pending_order_id, controller.signal);
          if (controller.signal.aborted) return;
          if (!isPendingPlanOrder(order, planId, planItem.id, planItem.product_id)) {
            setPlanIssue('订单状态已变化，请到“我的订单”查看最新记录。');
            return;
          }
          setCreatedOrder(order);
          setCurrentStep(4);
        }
      } catch (reason) {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 401) {
          onSessionExpired();
          return;
        }
        setPlanIssue(reason instanceof Error ? reason.message : '无法加载原方案或订单，请稍后重试。');
      } finally {
        if (!controller.signal.aborted) setLoadingPlan(false);
      }
    }
    void loadItemSummary();
    return () => controller.abort();
  }, [itemId, onSessionExpired, planId, productId, session.accessToken]);

  const handleQuoteChange = useCallback((nextQuote: PremiumQuote | null) => {
    setQuote(nextQuote);
    setHealthAbnormal(null);
    setAbnormalItems([]);
    setHealthNote('');
    if (nextQuote?.guardian_required) {
      setPartyForm((prev) => prev.relationToHolder === 'child' ? prev : {
        ...prev, relationToHolder: 'child', insuredName: '', insuredIdNo: '', insuredPhone: '', insuredBirthDate: '',
      });
    }
    setError(null);
  }, []);

  function updatePartyForm(patch: Partial<ApplicationPartyForm>) {
    setPartyForm((prev) => {
      const next = syncSelfInsuredFields({ ...prev, ...patch });
      if (next.insuredIdNo !== prev.insuredIdNo || next.relationToHolder !== prev.relationToHolder) {
        next.insuredGender = '';
      }
      return next;
    });
    setError(null);
    setManualReviewRequired(false);
  }

  function goManualUnderwriting() {
    const productName = summary?.productName ?? (productId ? `产品 #${productId}` : '目标保险产品');
    const prefill = quote?.guardian_required && !healthAbnormal
      ? `我想申请《${productName}》的人工核保复议，请转人工客服协助核实监护人投保资料。`
      : buildManualUnderwritingPrefill(productName, abnormalItems, healthNote);
    onManualReview(prefill);
  }

  async function submitUnderwritingAndCreateOrder() {
    if (!quote || submittingOrder) return;
    if (!skipHealth && healthAbnormal !== false) {
      setCurrentStep(2);
      setError('请先完成健康告知');
      return;
    }
    const validationError = validateApplicationPartyForm(
      partyForm,
      quote.answers['insured.age'],
      quote.guardian_required,
      quote.answers['insured.gender'],
    );
    if (validationError) {
      setError(validationError);
      return;
    }

    setSubmittingOrder(true);
    setError(null);
    setManualReviewRequired(false);
    try {
      const payload = buildOrderCreatePayload({
        quoteId: quote.id,
        planId,
        planItemId: itemId,
        clientRequestId: clientRequestIdRef.current,
        disclosuresAccepted,
        healthAbnormal: skipHealth ? null : healthAbnormal,
        abnormalItems,
        healthNote,
        form: partyForm,
      });
      const order = await createOrder(session.accessToken, payload);
      setCreatedOrder(order);
      setCurrentStep(4);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      if (reason instanceof ApiError && reason.code === 'UNDERWRITING_MANUAL_REVIEW_REQUIRED') {
        setManualReviewRequired(true);
      }
      setError(reason instanceof Error ? reason.message : '核保或下单失败，请稍后重试');
    } finally {
      setSubmittingOrder(false);
    }
  }

  async function pay() {
    if (!createdOrder || paying || cancelling || paid) return;
    setPaying(true);
    setError(null);
    try {
      const result = await payOrder(session.accessToken, createdOrder.id);
      setCreatedOrder(result.order);
      setPaymentResult(result);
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

  async function cancelAndEditOrder() {
    if (!createdOrder || paying || cancelling) return;
    setCancelling(true);
    setError(null);
    try {
      await cancelOrder(session.accessToken, createdOrder.id);
      setCreatedOrder(null);
      clientRequestIdRef.current = makeClientRequestId();
      setCurrentStep(quote ? 3 : 0);
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setError(reason instanceof Error ? reason.message : '取消订单失败，请稍后重试');
    } finally {
      setCancelling(false);
    }
  }

  const backLabel = fromHome ? '返回首页' : fromProfile ? '返回个人中心' : '返回顾问';
  const effectiveProductId = productId ? Number(productId) : null;
  const syncedParty = syncSelfInsuredFields(partyForm);
  const needsManualBirthDate =
    syncedParty.insuredIdNo.trim().length > 0 && !isStandardCnId18(syncedParty.insuredIdNo);
  const quotedAge = quote?.answers['insured.age'];
  const quotedGender = quote?.answers['insured.gender'];
  const idGender = parseGenderFromIdNo(syncedParty.insuredIdNo);
  const requiresGender = quotedGender === 'male' || quotedGender === 'female';
  const parsedIdAge = isStandardCnId18(syncedParty.insuredIdNo)
    ? parseAgeFromIdNo(syncedParty.insuredIdNo)
    : parseAgeFromBirthDate(syncedParty.insuredBirthDate);
  const idAgeMismatch =
    parsedIdAge !== null &&
    typeof quotedAge === 'number' &&
    parsedIdAge !== quotedAge;

  const orderSnapshot = (createdOrder?.recommendation_snapshot ?? {}) as Record<string, unknown>;
  const skipHealth = (quote?.health_disclosure_required ?? orderSnapshot.health_disclosure_required) === false;
  const visibleSteps = skipHealth ? APPLICATION_STEPS.filter((_, index) => index !== 2) : APPLICATION_STEPS;
  const visibleStep = skipHealth && currentStep > 2 ? currentStep - 1 : currentStep;
  const snapHolder = (orderSnapshot.holder ?? {}) as Record<string, unknown>;
  const snapInsured = (orderSnapshot.insured ?? {}) as Record<string, unknown>;
  const snapBeneficiary = (orderSnapshot.beneficiary ?? {}) as Record<string, unknown>;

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
            {backLabel}
          </Button>
        </div>
      </header>

      <main className="application-shell">
        <section className="application-header">
          <div>
            <span>当前产品{summary?.category ? ` · ${formatCategoryLabel(summary.category)}` : ''}</span>
            <h1>{summary?.productName ?? (productId ? `产品 ID：${productId}` : '未选择产品')}</h1>
            <p>
              {summary?.insurer ? `${summary.insurer}承保` : '按真实试算、告知与核保流程填写投保单。'}
              {createdOrder
                ? ` · 订单年缴保费 ${formatQuoteCurrency(createdOrder.total_premium)}`
                : quote
                  ? ` · 当前试算年缴 ${formatQuoteCurrency(quote.total_premium)}`
                  : summary?.budget
                    ? ` · 年缴参考 ¥${summary.budget}`
                    : ''}
            </p>
            {summary?.reason ? <p>{summary.reason}</p> : null}
          </div>
        </section>

        <section className="application-flow">
          <Steps current={paid ? visibleSteps.length : visibleStep} items={visibleSteps} />
          {error ? (
            <Alert
              showIcon
              type="error"
              message={error}
              action={
                manualReviewRequired ? (
                  <Button
                    size="small"
                    type="primary"
                    icon={<CustomerServiceOutlined />}
                    onClick={goManualUnderwriting}
                  >
                    转人工核保复议
                  </Button>
                ) : null
              }
            />
          ) : null}

          {loadingPlan ? (
            <div className="chat-loading"><Spin /></div>
          ) : planIssue ? (
            <Alert
              className="application-plan-issue"
              showIcon
              type="warning"
              message={planIssue}
              action={onNavigate && (
                <Button onClick={() => onNavigate('/profile?tab=orders')}>前往我的订单</Button>
              )}
            />
          ) : paid ? (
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
          ) : (
            <div className="application-step-body">
              <h2>{APPLICATION_STEPS[currentStep].title}</h2>

              {currentStep === 0 ? (
                effectiveProductId && Number.isInteger(effectiveProductId) && effectiveProductId > 0 ? (
                  <PricingCalculator
                    accessToken={session.accessToken}
                    productId={effectiveProductId}
                    insuredProfile={insuredProfile}
                    quote={quote}
                    onQuoteChange={handleQuoteChange}
                    onNext={() => setCurrentStep(1)}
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

              {currentStep === 1 ? (
                <div className="application-disclosure-list">
                  {CUSTOMER_DISCLOSURES.map((item) => (
                    <div key={item.title} className="application-disclosure-item">
                      <strong>{item.title}</strong>
                      <p>{item.detail}</p>
                    </div>
                  ))}
                  <Checkbox
                    checked={disclosuresAccepted}
                    onChange={(event) => {
                      setDisclosuresAccepted(event.target.checked);
                      setError(null);
                    }}
                  >
                    我已仔细阅读并充分理解以上客户告知、保险条款及演示说明，确认继续投保
                  </Checkbox>
                </div>
              ) : null}

              {currentStep === 2 ? (
                <div className="application-health-section">
                  <p>请确认被保人是否存在以下任一情况，请按实际情况如实回答：</p>
                  <ul className="application-health-questions">
                    {HEALTH_DISCLOSURE_QUESTIONS.map((q) => (
                      <li key={q}>{q}</li>
                    ))}
                  </ul>
                  <Radio.Group
                    value={healthAbnormal}
                    onChange={(event) => {
                      const nextAbnormal = Boolean(event.target.value);
                      setHealthAbnormal(nextAbnormal);
                      if (!nextAbnormal) {
                        setAbnormalItems([]);
                        setHealthNote('');
                      }
                      setError(null);
                      setManualReviewRequired(false);
                    }}
                    className="application-health-choice"
                  >
                    <Radio value={false}>以上情况均无（符合标准承保条件）</Radio>
                    <Radio value={true}>存在上述任一情况（部分异常）</Radio>
                  </Radio.Group>

                  {healthAbnormal ? (
                    <div className="application-health-abnormal">
                      <Alert
                        showIcon
                        type="warning"
                        message="健康告知存在异常，暂不支持在线自动标准承保"
                        description="您可勾选具体异常项并点击下方「转人工核保复议」，系统将携带本次产品与情况跳转智能顾问协助提交人工核保工单。"
                      />
                      <Checkbox.Group
                        value={abnormalItems}
                        options={HEALTH_DISCLOSURE_QUESTIONS.map((q) => ({ label: q, value: q }))}
                        onChange={(vals) => setAbnormalItems(vals.map(String))}
                        className="application-abnormal-checks"
                      />
                      <Input.TextArea
                        value={healthNote}
                        onChange={(event) => setHealthNote(event.target.value)}
                        placeholder="补充说明（可选，例如确诊时间、目前复查或控制情况）"
                        maxLength={300}
                        autoSize={{ minRows: 2, maxRows: 4 }}
                      />
                      <div>
                        <Button type="primary" icon={<CustomerServiceOutlined />} onClick={goManualUnderwriting}>
                          转人工核保复议
                        </Button>
                      </div>
                    </div>
                  ) : null}
                </div>
              ) : null}

              {currentStep === 3 ? (
                <div className="application-party-form">
                  {quote?.guardian_required && (
                    <Alert type="info" showIcon message="请由父母或法定监护人投保，并分别填写监护人与孩子的证件信息。" />
                  )}
                  <div className="application-party-block">
                    <h3>投保人信息</h3>
                    <div className="pricing-form-grid">
                      <label className="pricing-field">
                        <span className="pricing-field__label">投保人姓名 <span aria-hidden="true">*</span></span>
                        <Input
                          value={partyForm.holderName}
                          placeholder="请输入投保人真实姓名"
                          onChange={(e) => updatePartyForm({ holderName: e.target.value })}
                        />
                      </label>
                      <label className="pricing-field">
                        <span className="pricing-field__label">投保人证件号 <span aria-hidden="true">*</span></span>
                        <Input
                          value={partyForm.holderIdNo}
                          placeholder={quote?.guardian_required ? '监护人须满18周岁，其他证件转人工核实' : '18位身份证号或6-24位证件号'}
                          onChange={(e) => updatePartyForm({ holderIdNo: e.target.value })}
                        />
                      </label>
                      <label className="pricing-field">
                        <span className="pricing-field__label">投保人手机号 <span aria-hidden="true">*</span></span>
                        <Input
                          value={partyForm.holderPhone}
                          placeholder="请输入11位手机号"
                          onChange={(e) => updatePartyForm({ holderPhone: e.target.value })}
                        />
                      </label>
                      <label className="pricing-field">
                        <span className="pricing-field__label">被保人与投保人关系 <span aria-hidden="true">*</span></span>
                        <Select
                          value={partyForm.relationToHolder}
                          disabled={quote?.guardian_required}
                          options={quote?.guardian_required ? [{value: 'child', label: '子女或被监护人'}] : RELATION_OPTIONS.map((opt) => ({
                            value: opt.value,
                            label: opt.label,
                          }))}
                          onChange={(next) => updatePartyForm({ relationToHolder: next })}
                        />
                      </label>
                    </div>
                  </div>

                  <div className="application-party-block">
                    <div className="application-party-block__head">
                      <h3>被保人信息</h3>
                      {partyForm.relationToHolder === 'self' ? (
                        <Tag color="cyan">已自动同步投保人信息</Tag>
                      ) : null}
                    </div>
                    <div className="pricing-form-grid">
                      <label className="pricing-field">
                        <span className="pricing-field__label">被保人姓名 <span aria-hidden="true">*</span></span>
                        <Input
                          value={partyForm.insuredName}
                          disabled={partyForm.relationToHolder === 'self'}
                          placeholder="请输入被保人真实姓名"
                          onChange={(e) => updatePartyForm({ insuredName: e.target.value })}
                        />
                      </label>
                      <label className="pricing-field">
                        <span className="pricing-field__label">被保人证件号 <span aria-hidden="true">*</span></span>
                        <Input
                          value={partyForm.insuredIdNo}
                          disabled={partyForm.relationToHolder === 'self'}
                          placeholder="18位身份证号或6-24位证件号"
                          onChange={(e) => updatePartyForm({ insuredIdNo: e.target.value })}
                        />
                      </label>
                      <label className="pricing-field">
                        <span className="pricing-field__label">被保人联系电话 <span aria-hidden="true">*</span></span>
                        <Input
                          value={partyForm.insuredPhone}
                          disabled={partyForm.relationToHolder === 'self'}
                          placeholder="请输入11位手机号"
                          onChange={(e) => updatePartyForm({ insuredPhone: e.target.value })}
                        />
                      </label>
                      {needsManualBirthDate ? (
                        <label className="pricing-field">
                          <span className="pricing-field__label">被保人出生日期 <span aria-hidden="true">*</span></span>
                          <Input
                            type="date"
                            value={partyForm.insuredBirthDate}
                            onChange={(e) => updatePartyForm({ insuredBirthDate: e.target.value })}
                          />
                          <small className="pricing-field__hint">非 18 位身份证需填写出生日期以核对投保年龄</small>
                        </label>
                      ) : null}
                      {idGender ? (
                        <div className="pricing-field">
                          <span className="pricing-field__label">被保人性别</span>
                          <span>{idGender === 'male' ? '男' : '女'}（根据居民身份证识别）</span>
                        </div>
                      ) : requiresGender ? (
                        <label className="pricing-field">
                          <span className="pricing-field__label">被保人性别 <span aria-hidden="true">*</span></span>
                          <Select
                            aria-label="被保人性别"
                            value={partyForm.insuredGender || undefined}
                            placeholder="请按证件信息选择被保人性别"
                            options={[{ value: 'male', label: '男' }, { value: 'female', label: '女' }]}
                            onChange={(value) => updatePartyForm({ insuredGender: value })}
                          />
                          <small className="pricing-field__hint">用于核对第 1 步的试算条件</small>
                        </label>
                      ) : null}
                    </div>
                    {idAgeMismatch ? (
                      <Alert
                        showIcon
                        type="warning"
                        message={`被保人实际周岁为 ${parsedIdAge} 周岁，与第 1 步试算年龄（${quotedAge} 周岁）不一致，提交核保时将被拦截`}
                      />
                    ) : null}
                  </div>

                  <div className="application-party-block">
                    <h3>受益人设置</h3>
                    <Radio.Group
                      value={partyForm.beneficiaryType}
                      onChange={(e) => updatePartyForm({ beneficiaryType: e.target.value })}
                    >
                      <Radio value="legal">法定受益人</Radio>
                      <Radio value="designated">指定受益人</Radio>
                    </Radio.Group>
                    {partyForm.beneficiaryType === 'designated' ? (
                      <div className="pricing-form-grid">
                        <label className="pricing-field">
                          <span className="pricing-field__label">受益人姓名 <span aria-hidden="true">*</span></span>
                          <Input
                            value={partyForm.beneficiaryName}
                            placeholder="请输入受益人姓名"
                            onChange={(e) => updatePartyForm({ beneficiaryName: e.target.value })}
                          />
                        </label>
                        <label className="pricing-field">
                          <span className="pricing-field__label">与被保人关系 <span aria-hidden="true">*</span></span>
                          <Input
                            value={partyForm.beneficiaryRelation}
                            placeholder="例如：配偶 / 子女 / 父母"
                            onChange={(e) => updatePartyForm({ beneficiaryRelation: e.target.value })}
                          />
                        </label>
                        <label className="pricing-field">
                          <span className="pricing-field__label">受益比例（%） <span aria-hidden="true">*</span></span>
                          <Input
                            value={partyForm.beneficiaryRatio}
                            placeholder="1-100"
                            onChange={(e) => updatePartyForm({ beneficiaryRatio: e.target.value })}
                          />
                        </label>
                      </div>
                    ) : null}
                  </div>
                </div>
              ) : null}

              {currentStep === 4 && createdOrder ? (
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
                      <dd>{createdOrder.order_number}</dd>
                    </div>
                    <div>
                      <dt>关联报价单</dt>
                      <dd>{createdOrder.quote_ids[0] ?? quote?.id ?? '—'}</dd>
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
                      <dd>{formatCoveragePeriod(createdOrder.items[0]?.coverage_period)}</dd>
                    </div>
                    <div>
                      <dt>应付年缴保费</dt>
                      <dd className="application-checkout-price">
                        {formatQuoteCurrency(createdOrder.total_premium)}
                      </dd>
                    </div>
                  </dl>
                </div>
              ) : null}

              {currentStep > 0 && <div className="application-actions">
                {currentStep < 4 ? (
                  <Button
                    disabled={submittingOrder}
                    onClick={() => {
                      setError(null);
                      setManualReviewRequired(false);
                      setCurrentStep((step) => skipHealth && step === 3 ? 1 : step - 1);
                    }}
                  >
                    上一步
                  </Button>
                ) : null}

                {currentStep === 1 ? (
                  <Button
                    type="primary"
                    disabled={!disclosuresAccepted}
                    onClick={() => setCurrentStep(skipHealth ? 3 : 2)}
                  >
                    下一步
                  </Button>
                ) : null}

                {currentStep === 2 ? (
                  <Button
                    type="primary"
                    disabled={healthAbnormal !== false}
                    onClick={() => setCurrentStep(3)}
                  >
                    下一步
                  </Button>
                ) : null}

                {currentStep === 3 ? (
                  <Button
                    type="primary"
                    loading={submittingOrder}
                    disabled={!quote}
                    onClick={() => void submitUnderwritingAndCreateOrder()}
                  >
                    提交核保并生成订单
                  </Button>
                ) : null}

                {currentStep === 4 ? (
                  <>
                    <Button
                      loading={cancelling}
                      disabled={paying}
                      onClick={() => void cancelAndEditOrder()}
                    >
                      {quote ? '取消订单并返回修改' : '取消订单并重新试算'}
                    </Button>
                    <Button
                      type="primary"
                      icon={<PayCircleOutlined />}
                      loading={paying}
                      disabled={!createdOrder || cancelling}
                      onClick={() => void pay()}
                    >
                      确认模拟支付
                    </Button>
                  </>
                ) : null}
              </div>}
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
