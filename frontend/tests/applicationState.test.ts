import assert from 'node:assert/strict';
import test from 'node:test';

import {
  buildManualUnderwritingPrefill,
  buildOrderCreatePayload,
  createInitialPartyForm,
  formatCoveragePeriod,
  isPendingPlanOrder,
  isStandardCnId18,
  maskIdNoPreview,
  parseAgeFromBirthDate,
  parseAgeFromIdNo,
  syncSelfInsuredFields,
  validateApplicationPartyForm,
} from '../src/applicationState.ts';

function idNoForBirth(year: number, month = 1, day = 1): string {
  const m = String(month).padStart(2, '0');
  const d = String(day).padStart(2, '0');
  return `110101${year}${m}${d}1234`;
}

test('syncSelfInsuredFields 仅在关系为本人时自动同步投保人信息', () => {
  const base = createInitialPartyForm('林小安');
  base.holderIdNo = idNoForBirth(1995);
  base.holderPhone = '13800138000';
  const synced = syncSelfInsuredFields(base);
  assert.equal(synced.insuredName, '林小安');
  assert.equal(synced.insuredIdNo, base.holderIdNo);
  assert.equal(synced.insuredPhone, '13800138000');

  const spouseForm = { ...synced, relationToHolder: 'spouse' as const, insuredName: '林伴侣' };
  const unsynced = syncSelfInsuredFields(spouseForm);
  assert.equal(unsynced.insuredName, '林伴侣');
});

test('parseAgeFromIdNo 与 maskIdNoPreview 正确解析周岁并脱敏', () => {
  const ref = new Date(2026, 11, 11);
  assert.equal(parseAgeFromIdNo(idNoForBirth(1996, 1, 1), ref), 30);
  assert.equal(parseAgeFromIdNo(idNoForBirth(1996, 12, 20), ref), 29);
  assert.equal(parseAgeFromIdNo('110101199602301234', ref), null);
  assert.equal(maskIdNoPreview('110101199601011234'), '110101********1234');
});

test('buildManualUnderwritingPrefill 生成包含产品名与异常项的复议描述', () => {
  const msg = buildManualUnderwritingPrefill(
    '达尔文12号',
    ['近2年住院'],
    '甲状腺结节 3 级',
  );
  assert.match(msg, /达尔文12号/);
  assert.match(msg, /近2年住院/);
  assert.match(msg, /甲状腺结节 3 级/);
  assert.match(msg, /转人工/);
});

test('validateApplicationPartyForm 校验手机、证件号、出生年龄匹配与指定受益人', () => {
  const id30 = idNoForBirth(new Date().getFullYear() - 30);
  const valid = {
    ...createInitialPartyForm('林小安'),
    holderIdNo: id30,
    holderPhone: '13800138000',
  };
  assert.equal(validateApplicationPartyForm(valid, 30), null);
  assert.match(validateApplicationPartyForm(valid, 45) ?? '', /不一致/);

  const badPhone = { ...valid, holderPhone: '12345' };
  assert.match(validateApplicationPartyForm(badPhone, 30) ?? '', /手机号/);

  const badDesignated = {
    ...valid,
    beneficiaryType: 'designated' as const,
    beneficiaryName: '林小乐',
    beneficiaryRelation: '子女',
    beneficiaryRatio: '120',
  };
  assert.match(validateApplicationPartyForm(badDesignated, 30) ?? '', /1–100/);

  // 非 18 位证件必须填写出生日期且核对试算年龄
  assert.equal(isStandardCnId18('PASS123456'), false);
  const passportMissing = { ...valid, holderIdNo: 'PASS123456' };
  assert.match(validateApplicationPartyForm(passportMissing, 30) ?? '', /出生日期/);

  const yearMinus45 = new Date().getFullYear() - 45;
  const passportMismatch = { ...passportMissing, insuredBirthDate: `${yearMinus45}-01-01` };
  assert.match(validateApplicationPartyForm(passportMismatch, 30) ?? '', /不一致/);

  const yearMinus30 = new Date().getFullYear() - 30;
  const passportValid = { ...passportMissing, insuredBirthDate: `${yearMinus30}-01-01` };
  assert.equal(validateApplicationPartyForm(passportValid, 30), null);
  assert.equal(parseAgeFromBirthDate(`${yearMinus30}-01-01`, new Date(new Date().getFullYear(), 11, 1)), 30);
});

test('核保按北京时间核算周岁，差一岁、越过少儿上限或缺少报价年龄都不能提交', () => {
  const year = Number(new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Shanghai', year: 'numeric' }).format(new Date()));
  const form = {
    ...createInitialPartyForm('林小安'), holderPhone: '13800138000', holderIdNo: idNoForBirth(year - 31),
  };
  assert.match(validateApplicationPartyForm(form, 30) ?? '', /不一致/);
  assert.match(validateApplicationPartyForm(form, 32) ?? '', /不一致/);
  assert.match(validateApplicationPartyForm(form, undefined) ?? '', /试算/);
  assert.match(validateApplicationPartyForm({ ...form, holderIdNo: idNoForBirth(year - 18) }, 17) ?? '', /不一致/);
  const passport = { ...form, holderIdNo: 'PASS123456', insuredBirthDate: `${year - 31}-01-01` };
  assert.match(validateApplicationPartyForm(passport, 30) ?? '', /不一致/);
  assert.equal(parseAgeFromBirthDate('1996-06-09', new Date('2026-06-08T15:59:59Z')), 29);
  assert.equal(parseAgeFromBirthDate('1996-06-09', new Date('2026-06-08T16:00:00Z')), 30);
});

test('确认支付展示原订单保障期限，缺失或未知值不猜测为一年或终身', () => {
  assert.equal(formatCoveragePeriod('lifetime'), '终身');
  assert.equal(formatCoveragePeriod('to_70'), '至70周岁');
  assert.equal(formatCoveragePeriod('30y'), '30年');
  assert.equal(formatCoveragePeriod('1y'), '1年');
  assert.equal(formatCoveragePeriod(null), '待核对');
  assert.equal(formatCoveragePeriod('unknown'), '待核对');
});

test('buildOrderCreatePayload 规范化下单请求载荷', () => {
  const id30 = idNoForBirth(new Date().getFullYear() - 30);
  const form = {
    ...createInitialPartyForm('林小安'),
    holderIdNo: id30,
    holderPhone: '138 0013 8000',
    beneficiaryType: 'designated' as const,
    beneficiaryName: '林小乐',
    beneficiaryRelation: '子女',
    beneficiaryRatio: '50',
  };
  const payload = buildOrderCreatePayload({
    quoteId: 'q-1',
    planId: 'p-1',
    planItemId: 'i-1',
    clientRequestId: 'req-1',
    disclosuresAccepted: true,
    healthAbnormal: false,
    abnormalItems: ['误选'],
    healthNote: '不应携带',
    form,
  });
  assert.equal(payload.insured.phone, '13800138000');
  assert.deepEqual(payload.health_disclosure, {
    has_abnormal: false,
    abnormal_items: [],
    note: undefined,
  });
  assert.deepEqual(payload.beneficiary, {
    type: 'designated',
    name: '林小乐',
    relation: '子女',
    ratio: 50,
  });
  assert.equal(payload.insured.birth_date, undefined);

  const passportPayload = buildOrderCreatePayload({
    quoteId: 'q-2',
    disclosuresAccepted: true,
    healthAbnormal: false,
    abnormalItems: [],
    healthNote: '',
    form: { ...form, holderIdNo: 'PASS123456', insuredBirthDate: '1996-05-01' },
  });
  assert.equal(passportPayload.insured.birth_date, '1996-05-01');
});

test('继续投保只恢复当前方案、明细和产品匹配的待支付订单', () => {
  const item = { plan_id: 'p1', plan_item_id: 'i1', product_id: 13 };
  const order = { status: 'pending_payment', items: [item], recommendation_snapshot: null };
  assert.equal(isPendingPlanOrder(order, 'p1', 'i1', 13), true);
  assert.equal(isPendingPlanOrder(order, 'p2', 'i1', 13), false);
  assert.equal(isPendingPlanOrder(order, 'p1', 'i2', 13), false);
  assert.equal(isPendingPlanOrder(order, 'p1', 'i1', 16), false);
  assert.equal(isPendingPlanOrder({ ...order, status: 'cancelled' }, 'p1', 'i1', 13), false);
  assert.equal(isPendingPlanOrder({ ...order, status: 'completed' }, 'p1', 'i1', 13), false);
  assert.equal(isPendingPlanOrder({ ...order, items: [{ product_id: 13 }], recommendation_snapshot: item }, 'p1', 'i1', 13), true);
  assert.equal(isPendingPlanOrder({ ...order, recommendation_snapshot: { ...item, plan_id: 'p2' } }, 'p1', 'i1', 13), false);
  assert.equal(isPendingPlanOrder({ ...order, recommendation_snapshot: { ...item, plan_item_id: 'i2' } }, 'p1', 'i1', 13), false);
  assert.equal(isPendingPlanOrder({
    ...order, items: [{ product_id: 13, plan_id: 'p1' }], recommendation_snapshot: { plan_item_id: 'i1' },
  }, 'p1', 'i1', 13), false);
});

test('居民身份证性别与试算不一致时不能提交，自动识别不会重复声明字段', () => {
  const year = Number(new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Shanghai', year: 'numeric' }).format(new Date()));
  const form = { ...createInitialPartyForm('林小安'), holderIdNo: idNoForBirth(year - 30), holderPhone: '13800138000' };
  assert.match(validateApplicationPartyForm(form, 30, false, 'female') ?? '', /性别.*不一致/);
  assert.equal(validateApplicationPartyForm(form, 30, false, 'male'), null);
  const payload = buildOrderCreatePayload({ quoteId: 'q1', disclosuresAccepted: true, healthAbnormal: false, abnormalItems: [], healthNote: '', form });
  assert.equal(payload.insured.gender, undefined);
});

test('其它证件须主动声明含性别报价的被保人性别，不能默认采用试算值', () => {
  const year = Number(new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Shanghai', year: 'numeric' }).format(new Date()));
  const form = { ...createInitialPartyForm('林小安'), holderIdNo: 'PASS123456', holderPhone: '13800138000', insuredBirthDate: (year - 30) + '-01-01' };
  assert.match(validateApplicationPartyForm(form, 30, false, 'female') ?? '', /填写被保人性别/);
  assert.match(validateApplicationPartyForm({ ...form, insuredGender: 'male' }, 30, false, 'female') ?? '', /性别.*不一致/);
  assert.equal(validateApplicationPartyForm({ ...form, insuredGender: 'female' }, 30, false, 'female'), null);
  assert.equal(validateApplicationPartyForm(form, 30, false, undefined), null);
  const payload = buildOrderCreatePayload({ quoteId: 'q2', disclosuresAccepted: true, healthAbnormal: false, abnormalItems: [], healthNote: '', form: { ...form, insuredGender: 'female' } });
  assert.equal(payload.insured.gender, 'female');
});

test('监护人投保检查成年年龄，非本人投保不得重复使用同一证件', () => {
  const year = new Date(Date.now() + 8 * 3600_000).getUTCFullYear();
  const form = { ...createInitialPartyForm('家长甲'), holderIdNo: idNoForBirth(year - 17), holderPhone: '13800138000',
    relationToHolder: 'child' as const, insuredName: '孩子乙', insuredIdNo: idNoForBirth(year - 12), insuredPhone: '13800138000' };
  assert.match(validateApplicationPartyForm(form, 12, true) ?? '', /18/);
  assert.equal(validateApplicationPartyForm({ ...form, holderIdNo: idNoForBirth(year - 18) }, 12, true), null);
  assert.match(validateApplicationPartyForm({ ...form, holderIdNo: form.insuredIdNo }, 12) ?? '', /证件/);
});

test('未作答或免告知时不替用户发送无异常声明', () => {
  const input = { quoteId: 'q', disclosuresAccepted: true, healthAbnormal: null,
    abnormalItems: [], healthNote: '', form: createInitialPartyForm() };
  assert.equal(buildOrderCreatePayload(input).health_disclosure, undefined);
  assert.equal(buildOrderCreatePayload({ ...input, healthAbnormal: false }).health_disclosure?.has_abnormal, false);
});
