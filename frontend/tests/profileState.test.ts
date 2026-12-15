import assert from 'node:assert/strict';
import test from 'node:test';

import {
  claimStatusColor,
  claimStatusLabel,
  extractInsuredProfileEntries,
  formatDateOnly,
  formatInsuredProfileSummary,
  formatMoney,
  formatPaymentFrequency,
  orderStatusColor,
  orderStatusLabel,
  parseProfileTab,
  policyProfileLabel,
  policyStatusColor,
  policyStatusLabel,
  validateClaimDraft,
} from '../src/profileState.ts';

test('parseProfileTab 仅接收合法 tab，无效值回退 policies', () => {
  assert.equal(parseProfileTab(''), 'policies');
  assert.equal(parseProfileTab('?tab=orders'), 'orders');
  assert.equal(parseProfileTab('?tab=PLANS'), 'plans');
  assert.equal(parseProfileTab('?tab=claims'), 'claims');
  assert.equal(parseProfileTab('?tab=tickets'), 'tickets');
  assert.equal(parseProfileTab('?tab=TICKETS'), 'tickets');
  assert.equal(parseProfileTab('?tab=unknown'), 'policies');
});

test('保单、订单与理赔状态标签和颜色映射准确', () => {
  assert.equal(policyStatusLabel('active'), '保障中');
  assert.equal(policyStatusColor('active'), 'success');
  assert.equal(policyStatusLabel('expired'), '已到期');
  assert.equal(policyStatusLabel('custom'), 'custom');

  assert.equal(orderStatusLabel('completed'), '已完成');
  assert.equal(orderStatusColor('completed'), 'success');
  assert.equal(orderStatusLabel('pending_payment'), '待支付');
  assert.equal(orderStatusColor('pending_payment'), 'warning');

  assert.equal(claimStatusLabel('submitted'), '已提交');
  assert.equal(claimStatusColor('reviewing'), 'processing');
  assert.equal(claimStatusLabel('paid'), '已赔付');
  assert.equal(claimStatusColor('rejected'), 'error');
});

test('金额、日期和缴费频率格式化', () => {
  assert.equal(formatMoney(null), '—');
  assert.equal(formatMoney(''), '—');
  assert.equal(formatMoney(1200), '¥1,200.00');
  assert.equal(formatMoney('350.5'), '¥350.50');

  assert.equal(formatDateOnly(null), '—');
  assert.equal(formatDateOnly('2026-12-11T08:30:00Z'), '2026-12-11');

  assert.equal(formatPaymentFrequency('annual'), '年缴');
  assert.equal(formatPaymentFrequency('monthly'), '月缴');
  assert.equal(formatPaymentFrequency(null), '—');
});

test('validateClaimDraft 校验保单、金额格式与情况说明长度', () => {
  assert.equal(
    validateClaimDraft({ policyId: '', description: '住院治疗' }).error,
    '请选择需要理赔的保单',
  );
  assert.equal(
    validateClaimDraft({ policyId: 'p1', amount: '-10', description: '住院治疗' }).error,
    '申请理赔金额格式无效（最多保留两位小数）',
  );
  assert.equal(
    validateClaimDraft({ policyId: 'p1', amount: '12.345', description: '住院治疗' }).error,
    '申请理赔金额格式无效（最多保留两位小数）',
  );
  assert.equal(
    validateClaimDraft({ policyId: 'p1', amount: '', description: '短' }).error,
    '请填写至少 2 个字的理赔情况说明',
  );

  const ok = validateClaimDraft({
    policyId: 'p1',
    amount: '1500.50',
    description: '  急性阑尾炎住院治疗费用申请  ',
  });
  assert.equal(ok.error, null);
  assert.equal(ok.amount, 1500.5);
  assert.equal(ok.description, '急性阑尾炎住院治疗费用申请');

  const noAmount = validateClaimDraft({
    policyId: 'p1',
    amount: '  ',
    description: '门诊复查费用待核算',
  });
  assert.equal(noAmount.error, null);
  assert.equal(noAmount.amount, null);
});

test('历史保单资料单独标注来源，避免与出单时资料混淆', () => {
  const profile = { insured_profile: { age: 30 } };
  assert.equal(policyProfileLabel(profile), '历史方案画像（仅供参考）');
  assert.equal(policyProfileLabel({ ...profile, quote_answers: {} }), '历史方案画像（仅供参考）');
  assert.equal(policyProfileLabel({ ...profile, quote_answers: { 'insured.age': 0 } }), '投保时被保险人信息');
});

test('保单展示以实际试算为准，不混用原方案中的年龄、社保和职业', () => {
  const previous = { 年龄: '30岁', gender: 'male', 社保: '有', occupation: '旧职业' };
  const snapshot = {
    insured_profile: previous,
    quote_answers: { 'insured.age': 40, 'insured.social_security': 'no', 'insured.gender': 'female' },
  };
  assert.equal(formatInsuredProfileSummary(snapshot), '年龄：40岁 · 性别：女 · 社保 / 已有保障：无社保');
  assert.deepEqual(extractInsuredProfileEntries(snapshot).map(({ value }) => value), ['40岁', '女', '无社保']);
  assert.equal(snapshot.insured_profile.年龄, '30岁');
});

test('直投可展示零岁和职业类别，只有部分报价时不补入旧画像', () => {
  const snapshot = { quote_answers: {
    'insured.age': 0, 'insured.occupation_class': '1-4', 'insured.social_security': 'yes',
  } };
  assert.equal(formatInsuredProfileSummary(snapshot), '年龄：0岁 · 职业 / 身份：1-4类 · 社保 / 已有保障：有社保');
  assert.equal(formatInsuredProfileSummary({ insured_profile: { age: 28 }, quote_answers: {
    'insured.gender': 'male',
  } }), '性别：男');
  assert.equal(formatInsuredProfileSummary({ insured_profile: { social_security: 'no' } }), '社保 / 已有保障：无社保');
});

test('extractInsuredProfileEntries 与 formatInsuredProfileSummary 兼容中英文方案画像', () => {
  assert.deepEqual(extractInsuredProfileEntries(null), []);
  assert.equal(formatInsuredProfileSummary(undefined), null);

  const zhSnapshot = {
    insured_profile: {
      关系: '用户女朋友',
      年龄: '23岁',
      性别: '女',
      身份: '在职人员（有五险一金）',
      已有保障: '单位五险一金',
      年预算: '1000元以内',
    },
  };
  const zhEntries = extractInsuredProfileEntries(zhSnapshot);
  assert.equal(zhEntries[0].label, '被保对象');
  assert.equal(zhEntries[0].value, '用户女朋友');
  assert.equal(
    formatInsuredProfileSummary(zhSnapshot),
    '年龄：23岁 · 性别：女 · 职业 / 身份：在职人员（有五险一金） · 社保 / 已有保障：单位五险一金',
  );

  const enSnapshot = {
    insured_profile: {
      age: 23,
      gender: '男',
      social_security: true,
      occupation: '在校研究生',
    },
  };
  assert.equal(
    formatInsuredProfileSummary(enSnapshot),
    '年龄：23岁 · 性别：男 · 职业 / 身份：在校研究生 · 社保 / 已有保障：有社保',
  );

  // 未收录的画像键名也带标签，避免裸数字（如 test1 曾显示 "48 · 46 · 1000"）
  const unknownKeys = {
    insured_profile: { age: 48, 身高: 46, 预算: 1000 },
  };
  assert.equal(
    formatInsuredProfileSummary(unknownKeys),
    '年龄：48岁 · 身高：46 · 预算：1000',
  );

  // test1 真实画像：父母年龄与年度总预算，应映射为友好中文标签与单位
  const parentSnapshot = {
    insured_profile: { father_age: 48, mother_age: 46, total_annual_budget: 1000 },
  };
  // 摘要按既有语义排除预算类字段，预算在详情抽屉中单独展示
  assert.equal(
    formatInsuredProfileSummary(parentSnapshot),
    '父亲年龄：48岁 · 母亲年龄：46岁',
  );
  const parentEntries = extractInsuredProfileEntries(parentSnapshot);
  assert.deepEqual(
    parentEntries.map((item) => item.label),
    ['父亲年龄', '母亲年龄', '年缴预算'],
  );
});
