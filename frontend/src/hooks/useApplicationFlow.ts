import { useCallback, useEffect, useRef, useState } from 'react';

import {
  ApiError,
  cancelOrder,
  createOrder,
  getInsurancePlan,
  getOrder,
  getProduct,
  payOrder,
} from '../api';
import {
  buildManualUnderwritingPrefill,
  buildOrderCreatePayload,
  createInitialPartyForm,
  isPendingPlanOrder,
  isStandardCnId18,
  parseAgeFromBirthDate,
  parseAgeFromIdNo,
  parseGenderFromIdNo,
  syncSelfInsuredFields,
  validateApplicationPartyForm,
  type ApplicationPartyForm,
} from '../applicationState';
import { makeClientRequestId } from '../requestId';
import type {
  AuthSession,
  OrderPaymentResult,
  OrderRecord,
  PremiumQuote,
} from '../types';

export interface ApplicationItemSummary {
  productName: string;
  category?: string;
  insurer?: string;
  budget?: string | number | null;
  reason?: string | null;
}

export const APPLICATION_STEP_TITLES = [
  '保费试算',
  '客户告知',
  '健康告知',
  '保单信息',
  '确认支付',
] as const;

export function useApplicationFlow(options: {
  session: AuthSession;
  onManualReview: (prefill: string) => void;
  onSessionExpired: () => void;
}) {
  const { session, onManualReview, onSessionExpired } = options;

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
  const [loadingPlan, setLoadingPlan] = useState(Boolean(planId || productId));
  const [attempt, setAttempt] = useState(0);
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
      setLoadingPlan(true);
      setPlanIssue(null);
      try {
        const [product, planRaw] = await Promise.all([
          productId ? getProduct(productId, controller.signal).catch((reason) => {
            if (planId && reason instanceof ApiError && reason.status === 404) return null;
            throw reason;
          }) : null,
          planId
            ? getInsurancePlan(session.accessToken, planId, controller.signal)
            : Promise.resolve(null),
        ]);
        if (controller.signal.aborted) return;

        setInsuredProfile(planRaw?.insured_profile ?? null);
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
  }, [attempt, itemId, onSessionExpired, planId, productId, session.accessToken]);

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

  const orderSnapshot = (createdOrder?.recommendation_snapshot ?? {}) as Record<string, unknown>;
  const skipHealth = (quote?.health_disclosure_required ?? orderSnapshot.health_disclosure_required) === false;
  const visibleStepTitles = skipHealth
    ? APPLICATION_STEP_TITLES.filter((_, index) => index !== 2)
    : [...APPLICATION_STEP_TITLES];
  const visibleStep = skipHealth && currentStep > 2 ? currentStep - 1 : currentStep;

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

  return {
    productId,
    backLabel,
    effectiveProductId,
    currentStep,
    setCurrentStep,
    paying,
    cancelling,
    submittingOrder,
    paid,
    loadingPlan,
    retrySummary: () => setAttempt((value) => value + 1),
    planIssue,
    error,
    setError,
    manualReviewRequired,
    setManualReviewRequired,
    summary,
    insuredProfile,
    quote,
    handleQuoteChange,
    disclosuresAccepted,
    setDisclosuresAccepted,
    healthAbnormal,
    setHealthAbnormal,
    abnormalItems,
    setAbnormalItems,
    healthNote,
    setHealthNote,
    partyForm,
    updatePartyForm,
    createdOrder,
    paymentResult,
    skipHealth,
    visibleStepTitles,
    visibleStep,
    needsManualBirthDate,
    quotedAge,
    idGender,
    requiresGender,
    parsedIdAge,
    idAgeMismatch,
    goManualUnderwriting,
    submitUnderwritingAndCreateOrder,
    pay,
    cancelAndEditOrder,
  };
}
