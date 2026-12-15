import { CalculatorOutlined, CheckCircleOutlined } from '@ant-design/icons';
import { Alert, Button, InputNumber, Radio, Select, Skeleton, Tag } from 'antd';
import { useEffect, useRef, useState } from 'react';

import { ApiError, createPremiumQuote, getProductPricingSchema } from './api';
import {
  buildInitialPricingAnswers,
  formatQuoteCurrency,
  pricingModeMeta,
  quoteMatchesAnswers,
  availablePricingOptions,
  syncPricingPeriods,
  validatePricingAnswers,
} from './pricingState';
import type { PremiumQuote, PricingField, PricingSchema } from './types';

interface PricingCalculatorProps {
  accessToken: string;
  productId: number | string;
  insuredProfile?: Record<string, unknown> | null;
  quote: PremiumQuote | null;
  onQuoteChange: (quote: PremiumQuote | null) => void;
  onNext: () => void;
  onSessionExpired: () => void;
}

export function PricingCalculator({
  accessToken,
  productId,
  insuredProfile,
  quote: savedQuote,
  onQuoteChange,
  onNext,
  onSessionExpired,
}: PricingCalculatorProps) {
  const [schema, setSchema] = useState<PricingSchema | null>(null);
  const [answers, setAnswers] = useState<Record<string, unknown>>({});
  const [prefilledLabels, setPrefilledLabels] = useState<string[]>([]);
  const [loadingSchema, setLoadingSchema] = useState(true);
  const [calculating, setCalculating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [staleHint, setStaleHint] = useState(false);
  // 只在进入此步骤时恢复已试算的输入，新报价返回时无需重新请求表单。
  const [initialQuote] = useState(savedQuote);
  const activeRequest = useRef<AbortController | null>(null);
  const quote = schema && savedQuote && quoteMatchesAnswers(schema, answers, savedQuote)
    ? savedQuote : null;

  useEffect(() => {
    const controller = new AbortController();
    setLoadingSchema(true);
    setSchema(null);
    setCalculating(false);
    setError(null);
    setStaleHint(false);
    getProductPricingSchema(productId, 'premium_by_coverage', controller.signal)
      .then((loaded) => {
        if (controller.signal.aborted) return;
        if (loaded.product_id !== Number(productId)) throw new Error('试算产品已变化，请重新进入投保页');
        const init = buildInitialPricingAnswers(loaded, insuredProfile, initialQuote);
        if (initialQuote && !quoteMatchesAnswers(loaded, init.answers, initialQuote)) {
          onQuoteChange(null);
          setStaleHint(true);
        }
        setSchema(loaded);
        setAnswers(init.answers);
        setPrefilledLabels(init.prefilledLabels);
      })
      .catch((reason) => {
        if (reason instanceof DOMException && reason.name === 'AbortError') return;
        if (controller.signal.aborted) return;
        setError(reason instanceof Error ? reason.message : '试算参数加载失败');
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingSchema(false);
      });
    return () => {
      controller.abort();
      activeRequest.current?.abort();
      activeRequest.current = null;
    };
  }, [initialQuote, insuredProfile, onQuoteChange, productId]);

  function updateField(key: string, value: unknown) {
    if (!schema || answers[key] === value) return;
    setAnswers((prev) => syncPricingPeriods(schema, { ...prev, [key]: value }));
    setError(null);
    if (savedQuote || activeRequest.current) {
      activeRequest.current?.abort();
      activeRequest.current = null;
      setCalculating(false);
      setStaleHint(true);
      onQuoteChange(null);
    }
  }

  async function calculate() {
    if (!schema || activeRequest.current) return;
    const validationError = validatePricingAnswers(schema, answers);
    if (validationError) {
      setError(validationError);
      return;
    }
    const controller = new AbortController();
    activeRequest.current = controller;
    setCalculating(true);
    if (savedQuote) onQuoteChange(null);
    setError(null);
    try {
      const result = await createPremiumQuote(accessToken, {
        product_id: schema.product_id,
        scenario: schema.scenario,
        answers,
      }, controller.signal);
      if (controller.signal.aborted) return;
      if (!quoteMatchesAnswers(schema, answers, result)) {
        setError('报价与当前试算条件不一致，请重新计算保费。');
        return;
      }
      setStaleHint(false);
      onQuoteChange(result);
    } catch (reason) {
      if (controller.signal.aborted) return;
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setError(reason instanceof Error ? reason.message : '保费试算失败，请检查参数后重试');
    } finally {
      if (activeRequest.current === controller) {
        activeRequest.current = null;
        setCalculating(false);
      }
    }
  }

  function renderFieldInput(field: PricingField) {
    const value = answers[field.key];
    if (field.type === 'integer') {
      return (
        <div className="pricing-field__control">
          <InputNumber
            style={{ width: '100%' }}
            min={field.min ?? 0}
            max={field.max ?? 105}
            precision={0}
            value={typeof value === 'number' ? value : value !== undefined ? Number(value) : undefined}
            onChange={(next) => updateField(field.key, next ?? undefined)}
            addonAfter="周岁"
          />
          {field.min !== undefined && field.min !== null && field.max !== undefined && field.max !== null ? (
            <small className="pricing-field__hint">
              适用年龄：{field.min}–{field.max} 周岁
            </small>
          ) : null}
        </div>
      );
    }

    const options = schema ? availablePricingOptions(schema, field, answers) : [];
    if (options.length <= 4) {
      return (
        <div className="pricing-field__control">
          <Radio.Group
            value={value as string | number | undefined}
            onChange={(event) => updateField(field.key, event.target.value)}
            optionType="button"
            buttonStyle="solid"
            className="pricing-radio-group"
          >
            {options.map((opt) => (
              <Radio.Button key={String(opt.value)} value={opt.value}>
                {opt.label}
              </Radio.Button>
            ))}
          </Radio.Group>
          {field.type === 'plan_select' ? (() => {
            const current = options.find((opt) => String(opt.value) === String(value));
            return current?.description ? (
              <small className="pricing-field__hint">{current.description}</small>
            ) : null;
          })() : null}
        </div>
      );
    }

    return (
      <Select
        style={{ width: '100%' }}
        value={value as string | number | undefined}
        onChange={(next) => updateField(field.key, next)}
        options={options.map((opt) => ({ value: opt.value, label: opt.label }))}
      />
    );
  }

  if (loadingSchema) {
    return <Skeleton active paragraph={{ rows: 5 }} />;
  }

  if (!schema) {
    return (
      <Alert
        showIcon
        type="error"
        message="无法加载试算参数"
        description={error ?? '当前产品暂不支持保费试算'}
      />
    );
  }

  const modeMeta = pricingModeMeta(quote?.pricing_mode);

  return (
    <div className="pricing-calculator">
      {prefilledLabels.length > 0 ? (
        <Alert
          showIcon
          type="info"
          message={`已根据方案画像自动预填：${prefilledLabels.join('、')}`}
          description="您可以按实际投保条件调整下方参数并点击「计算保费」。"
        />
      ) : null}

      {schema.health_disclosure_required === false && (
        <Alert type="info" showIcon message="本产品免健康告知，确认客户告知后可直接填写保单信息。" />
      )}
      {schema.rules.some((rule) => rule.type === 'payment_matches_coverage') && (
        <Alert type="info" showIcon message="本产品的缴费期限与保障期限一致，选择保障期限后自动同步。" />
      )}
      <div className="pricing-form-grid">
        {schema.fields.map((field) => (
          <div key={field.key} className="pricing-field">
            <label className="pricing-field__label">
              {field.label}
              {field.required ? <span aria-hidden="true">*</span> : null}
            </label>
            {renderFieldInput(field)}
          </div>
        ))}
      </div>

      <div className="pricing-submit-bar">
        <span className="pricing-schema-source">
          {schema.source === 'configured'
            ? `专属试算模板（${schema.schema_version}）`
            : '按险种标准参数试算'}
        </span>
        <Button
          type="primary"
          icon={<CalculatorOutlined />}
          loading={calculating}
          onClick={() => void calculate()}
        >
          {quote ? '重新计算保费' : '计算保费'}
        </Button>
      </div>

      {error ? <Alert showIcon type="error" message={error} /> : null}
      {staleHint && !quote && !calculating && !error ? (
        <Alert
          showIcon
          type="warning"
          message="试算参数已调整，请点击「计算保费」获取最新报价。"
        />
      ) : null}

      {quote ? (
        <div className="pricing-quote-card" aria-live="polite">
          <div className="pricing-quote-card__header">
            <div>
              <span className="pricing-quote-card__eyebrow">
                <CheckCircleOutlined /> 试算报价已生成
              </span>
              <div className="pricing-quote-card__amount">
                <strong>{formatQuoteCurrency(quote.total_premium)}</strong>
                <small>/ 年</small>
              </div>
              <p className="pricing-quote-card__desc">{quote.mode_description}</p>
            </div>
            <Tag color={modeMeta.color}>{modeMeta.label}</Tag>
          </div>

          {quote.breakdown.length > 0 ? (
            <dl className="pricing-breakdown">
              {quote.breakdown.map((item, idx) => (
                <div key={`${item.label}-${idx}`} className="pricing-breakdown__row">
                  <dt>{item.label}</dt>
                  <dd>
                    <span>{item.value}</span>
                    {item.factor !== null && item.factor !== undefined ? (
                      <Tag>×{item.factor}</Tag>
                    ) : null}
                    {item.amount !== null && item.amount !== undefined ? (
                      <strong>{formatQuoteCurrency(item.amount)}</strong>
                    ) : null}
                  </dd>
                </div>
              ))}
            </dl>
          ) : null}

          {quote.notes.length > 0 ? (
            <ul className="pricing-quote-notes">
              {quote.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      <div className="application-actions">
        <Button type="primary" disabled={!quote || calculating} onClick={onNext}>
          下一步
        </Button>
      </div>
    </div>
  );
}
