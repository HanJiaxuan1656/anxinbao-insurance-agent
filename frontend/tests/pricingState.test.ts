import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildInitialPricingAnswers,
  formatMoneyOptionLabel,
  formatQuoteCurrency,
  pricingModeMeta,
  quoteMatchesAnswers,
  resolvePricingFieldOptions,
  validatePricingAnswers,
} from '../src/pricingState.ts';
import type { PricingSchema } from '../src/types.ts';

const SAMPLE_SCHEMA: PricingSchema = {
  product_id: 6,
  product_name: '众安尊享e生百万医疗险2026版',
  category: 'medical',
  insurer: '众安保险',
  scenario: 'premium_by_coverage',
  schema_id: null,
  schema_version: '2026-06-09.v1',
  source: 'configured',
  title: '众安尊享e生试算',
  fields: [
    {
      key: 'plan_code',
      label: '保障计划',
      type: 'plan_select',
      required: true,
      options_ref: 'plan_options',
    },
    {
      key: 'insured.age',
      label: '被保人年龄',
      type: 'integer',
      required: true,
      min: 0,
      max: 17,
    },
    {
      key: 'insured.gender',
      label: '被保人性别',
      type: 'select',
      required: true,
      options: [
        { value: 'male', label: '男' },
        { value: 'female', label: '女' },
      ],
    },
    {
      key: 'insured.social_security',
      label: '是否有社保',
      type: 'select',
      required: true,
      options: [
        { value: 'yes', label: '有' },
        { value: 'no', label: '无' },
      ],
    },
    {
      key: 'coverage.coverage_amount',
      label: '一般医疗保额',
      type: 'money',
      required: true,
      options: [1000000, 2000000],
    },
  ],
  plan_options: [
    { value: 'standard', label: '标准版' },
    { value: 'plus', label: '升级版' },
  ],
  rules: [],
  default_answers: {
    plan_code: 'standard',
    'insured.age': 5,
    'insured.gender': 'male',
    'insured.social_security': 'yes',
    'coverage.coverage_amount': 2000000,
  },
};

test('pricingModeMeta 与货币、金额选项格式化准确', () => {
  assert.deepEqual(pricingModeMeta('table'), { label: '费率表精准试算', color: 'green' });
  assert.deepEqual(pricingModeMeta('mock_adapter'), { label: '保司规则试算', color: 'blue' });
  assert.deepEqual(pricingModeMeta('demo_formula'), { label: '参考公式估算', color: 'gold' });
  assert.equal(formatMoneyOptionLabel(0), '0 元');
  assert.equal(formatMoneyOptionLabel(1000000), '100 万元');
  assert.equal(formatQuoteCurrency(600), '¥600.00');
  assert.equal(formatQuoteCurrency(null), '—');
});

test('resolvePricingFieldOptions 兼容 plan_options 引用与数字选项', () => {
  const planField = SAMPLE_SCHEMA.fields[0];
  const moneyField = SAMPLE_SCHEMA.fields[4];
  assert.equal(resolvePricingFieldOptions(planField, SAMPLE_SCHEMA.plan_options).length, 2);
  assert.deepEqual(resolvePricingFieldOptions(moneyField, []), [
    { value: 1000000, label: '100 万元' },
    { value: 2000000, label: '200 万元' },
  ]);
});

test('buildInitialPricingAnswers 支持画像预填并拦截越界年龄', () => {
  const valid = buildInitialPricingAnswers(SAMPLE_SCHEMA, {
    被保人年龄: '8岁',
    性别: '女',
    是否有社保: '无社保',
  });
  assert.equal(valid.answers['insured.age'], 8);
  assert.equal(valid.answers['insured.gender'], 'female');
  assert.equal(valid.answers['insured.social_security'], 'no');
  assert.deepEqual(valid.prefilledLabels, ['被保人年龄', '被保人性别', '是否有社保']);

  // 年龄超过该少儿产品上限 17，应回退默认值而不写入越界数字
  const outOfRange = buildInitialPricingAnswers(SAMPLE_SCHEMA, { age: 35 });
  assert.equal(outOfRange.answers['insured.age'], 5);
  assert.deepEqual(outOfRange.prefilledLabels, []);
});

test('validatePricingAnswers 校验必填项与整数范围', () => {
  assert.equal(validatePricingAnswers(SAMPLE_SCHEMA, SAMPLE_SCHEMA.default_answers), null);
  assert.match(
    validatePricingAnswers(SAMPLE_SCHEMA, { ...SAMPLE_SCHEMA.default_answers, 'insured.age': undefined }) ?? '',
    /被保人年龄/,
  );
  assert.match(
    validatePricingAnswers(SAMPLE_SCHEMA, { ...SAMPLE_SCHEMA.default_answers, 'insured.age': 20 }) ?? '',
    /不能大于 17/,
  );
});

test('试算只接受当前产品、版本与全部输入一致的有效报价', () => {
  const answers = { ...SAMPLE_SCHEMA.default_answers, 'insured.age': 8, 'coverage.deductible': 0 };
  const quote = {
    product_id: 6, schema_version: '2026-06-09.v1', answers: { ...answers }, expired: false,
  };
  assert.equal(quoteMatchesAnswers(SAMPLE_SCHEMA, answers, quote), true);
  for (const change of [
    { product_id: 16 }, { schema_version: 'newer' }, { expired: true },
    { answers: { ...answers, 'insured.age': 5 } },
    { answers: { ...answers, 'coverage.deductible': 10000 } },
    { answers: { ...answers, 'coverage.coverage_amount': 1000000 } },
    { answers: { ...answers, 'insured.social_security': 'no' } },
    { answers: { ...answers, plan_code: 'plus' } },
    { answers: { ...answers, 'insured.age': undefined } },
  ]) {
    assert.equal(quoteMatchesAnswers(SAMPLE_SCHEMA, answers, { ...quote, ...change }), false);
  }
});

test('返回试算页时保留已报价的选择，原画像不能覆盖用户填写的值', () => {
  const answers = { ...SAMPLE_SCHEMA.default_answers, 'insured.age': 11, plan_code: 'plus' };
  const quote = { product_id: 6, schema_version: '2026-06-09.v1', answers, expired: false };
  const restored = buildInitialPricingAnswers(SAMPLE_SCHEMA, { age: 9 }, quote);
  assert.equal(restored.answers['insured.age'], 11);
  assert.equal(restored.answers.plan_code, 'plus');
  assert.deepEqual(restored.prefilledLabels, []);
  const changed = buildInitialPricingAnswers(SAMPLE_SCHEMA, { age: 9 }, { ...quote, product_id: 16 });
  assert.equal(changed.answers['insured.age'], 9);
});

test('数字字符串默认值与后端归一化的整数、金额和零免赔额一致', () => {
  const schema: PricingSchema = {
    ...SAMPLE_SCHEMA,
    fields: [...SAMPLE_SCHEMA.fields, { key: 'deductible', label: '免赔额', type: 'money', required: false }],
    default_answers: { ...SAMPLE_SCHEMA.default_answers, 'insured.age': '8', deductible: '0.00' },
  };
  const { answers } = buildInitialPricingAnswers(schema);
  const quote = {
    product_id: 6, schema_version: schema.schema_version, expired: false,
    answers: { ...answers, 'insured.age': 8, deductible: 0, 'coverage.coverage_amount': '2000000.00' },
  };
  assert.equal(quoteMatchesAnswers(schema, answers, quote), true);
  for (const change of [
    { deductible: 1 }, { 'insured.age': '9' }, { 'coverage.coverage_amount': '2000000.01' },
    { deductible: null }, { deductible: '  ' }, { deductible: undefined }, { deductible: false },
  ]) {
    assert.equal(quoteMatchesAnswers(schema, { ...answers, ...change }, quote), false);
  }
  const omitted = { ...quote, answers: { ...quote.answers, deductible: undefined } };
  assert.equal(quoteMatchesAnswers(schema, { ...answers, deductible: '  ' }, omitted), true);
  const enumQuote = { ...quote, answers: { ...quote.answers, plan_code: 1 } };
  assert.equal(quoteMatchesAnswers(schema, { ...answers, plan_code: '1' }, enumQuote), false);
});

test('金额默认值及恢复值使用该档位的实际选项类型，控件显示正确选中项', () => {
  const schema: PricingSchema = {
    ...SAMPLE_SCHEMA,
    default_answers: { ...SAMPLE_SCHEMA.default_answers, 'coverage.coverage_amount': '1000000' },
  };
  assert.equal(buildInitialPricingAnswers(schema).answers['coverage.coverage_amount'], 1000000);
  const stringOptions: PricingSchema = {
    ...schema,
    fields: schema.fields.map((field) => field.type === 'money' ? { ...field, options: ['1000000', '2000000'] } : field),
  };
  const quote = { product_id: 6, schema_version: schema.schema_version, answers: SAMPLE_SCHEMA.default_answers, expired: false };
  assert.equal(buildInitialPricingAnswers(stringOptions, null, quote).answers['coverage.coverage_amount'], '2000000');
  assert.equal(quote.answers['coverage.coverage_amount'], 2000000);
});

test('非法数值不能通过试算校验，也不能让两个相同的非法输入匹配', () => {
  for (const key of ['insured.age', 'coverage.coverage_amount']) {
    for (const value of [false, true, [], {}, NaN, Infinity, 'Infinity', '0x10', 'abc']) {
      const answers = { ...SAMPLE_SCHEMA.default_answers, [key]: value };
      const quote = { product_id: 6, schema_version: SAMPLE_SCHEMA.schema_version, answers, expired: false };
      assert.notEqual(validatePricingAnswers(SAMPLE_SCHEMA, answers), null, `${key}: ${String(value)}`);
      assert.equal(quoteMatchesAnswers(SAMPLE_SCHEMA, answers, quote), false);
    }
  }
  assert.notEqual(validatePricingAnswers(SAMPLE_SCHEMA, { ...SAMPLE_SCHEMA.default_answers, 'insured.age': '8.5' }), null);
});

test('保障期限变更联动缴费期限，年龄预填后不允许缴费超过保障期', () => {
  const schema: PricingSchema = {
    ...SAMPLE_SCHEMA,
    fields: [
      { key: 'insured.age', type: 'integer', label: '年龄', required: true },
      { key: 'coverage.coverage_period', type: 'select', label: '保障', required: true, options: ['20y','30y','to_60','to_70'] },
      { key: 'coverage.payment_period', type: 'select', label: '缴费', required: true, options: ['10y','20y','30y','to_60','to_70'] },
    ],
    rules: [{ type: 'payment_matches_coverage' }],
    default_answers: { 'insured.age': 40, 'coverage.payment_period': '20y', 'coverage.coverage_period': '30y' },
  };
  assert.match(validatePricingAnswers(schema, schema.default_answers) ?? '', /缴费/);
  const aligned = buildInitialPricingAnswers(schema).answers;
  assert.equal(aligned['coverage.payment_period'], '30y');
  assert.equal(validatePricingAnswers(schema, aligned), null);
  assert.equal(validatePricingAnswers(schema, { ...aligned, 'coverage.coverage_period': 'to_70' }), null);
  schema.rules = [];
  schema.default_answers['coverage.coverage_period'] = 'to_70';
  const older = buildInitialPricingAnswers(schema, {age: 55}).answers;
  assert.equal(older['coverage.payment_period'], '10y');
});

test('方案年龄预填识别被保险人周岁，不把月龄或年龄段当成周岁', () => {
  const age = (profile: Record<string, unknown>) => buildInitialPricingAnswers(SAMPLE_SCHEMA, profile).answers['insured.age'];
  assert.equal(age({ 被保险人年龄: '8 周岁' }), 8);
  assert.equal(age({ age: '8个月' }), SAMPLE_SCHEMA.default_answers['insured.age']);
  assert.equal(age({ 年龄: '8-10岁' }), SAMPLE_SCHEMA.default_answers['insured.age']);
});
