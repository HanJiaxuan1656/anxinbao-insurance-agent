import type {
  BeneficiaryPayload,
  BeneficiaryType,
  InsuredRelation,
  OrderCreatePayload,
  OrderRecord,
} from './types';

export const CUSTOMER_DISCLOSURES: ReadonlyArray<{ title: string; detail: string }> = [
  {
    title: '如实告知义务',
    detail: '投保人及被保人应如实回答健康告知、职业及年龄等相关问询，未如实告知可能影响后续理赔结论。',
  },
  {
    title: '保障责任与免除条款',
    detail: '请仔细阅读保险条款中的保障范围、等待期、免赔额、赔付比例及责任免除章节。',
  },
  {
    title: '冷静期与退保说明',
    detail: '长期险通常设有犹豫期，犹豫期内退保无手续费损失，犹豫期后退保按现金价值退还可能存在损失。',
  },
  {
    title: '平台演示声明',
    detail: '本页面支付与保单签发为工程演示闭环，不发生真实资金划扣，生成的电子保单仅用于个人中心与理赔演示。',
  },
];

export const HEALTH_DISCLOSURE_QUESTIONS: ReadonlyArray<string> = [
  '最近 2 年内曾因疾病住院、接受手术或被医生建议住院/手术治疗',
  '患有或曾患恶性肿瘤、高血压（二级及以上）、糖尿病、冠心病、脑卒中或肝肾功能异常',
  '最近 1 年内体检发现结节、肿物、息肉或指标异常且尚未明确诊断',
  '目前或近 1 年内存在职业变更至 5 类及以上高危职业或参与高风险运动',
];

export const RELATION_OPTIONS: ReadonlyArray<{ value: InsuredRelation; label: string }> = [
  { value: 'self', label: '本人' },
  { value: 'spouse', label: '配偶' },
  { value: 'child', label: '子女' },
  { value: 'parent', label: '父母' },
];

export interface ApplicationPartyForm {
  holderName: string;
  holderIdNo: string;
  holderPhone: string;
  relationToHolder: InsuredRelation;
  insuredName: string;
  insuredIdNo: string;
  insuredPhone: string;
  insuredBirthDate: string;
  insuredGender: '' | 'male' | 'female';
  beneficiaryType: BeneficiaryType;
  beneficiaryName: string;
  beneficiaryRelation: string;
  beneficiaryRatio: string;
}

export function createInitialPartyForm(defaultName?: string | null): ApplicationPartyForm {
  const safeName = (defaultName ?? '').trim();
  return {
    holderName: safeName,
    holderIdNo: '',
    holderPhone: '',
    relationToHolder: 'self',
    insuredName: safeName,
    insuredIdNo: '',
    insuredPhone: '',
    insuredBirthDate: '',
    insuredGender: '',
    beneficiaryType: 'legal',
    beneficiaryName: '',
    beneficiaryRelation: '',
    beneficiaryRatio: '100',
  };
}

export function syncSelfInsuredFields(form: ApplicationPartyForm): ApplicationPartyForm {
  if (form.relationToHolder !== 'self') return form;
  return {
    ...form,
    insuredName: form.holderName,
    insuredIdNo: form.holderIdNo,
    insuredPhone: form.holderPhone,
  };
}

const PHONE_RE = /^1[3-9]\d{9}$/;
const ID_NO_RE = /^[0-9A-Za-z]{6,24}$/;
const CN_ID_18_RE = /^\d{17}[\dXx]$/;
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

export function isStandardCnId18(idNo: string): boolean {
  return CN_ID_18_RE.test(idNo.trim());
}

export function parseGenderFromIdNo(idNo: string): 'male' | 'female' | null {
  const cleaned = idNo.trim();
  if (!isStandardCnId18(cleaned)) return null;
  return Number(cleaned[16]) % 2 === 1 ? 'male' : 'female';
}

export function parseAgeFromBirthDate(birthDateStr: string, referenceDate = new Date()): number | null {
  const cleaned = birthDateStr.trim();
  if (!ISO_DATE_RE.test(cleaned)) return null;
  const [yearStr, monthStr, dayStr] = cleaned.split('-');
  const year = Number(yearStr);
  const month = Number(monthStr);
  const day = Number(dayStr);
  const birth = new Date(Date.UTC(year, month - 1, day));
  if (
    birth.getUTCFullYear() !== year ||
    birth.getUTCMonth() !== month - 1 ||
    birth.getUTCDate() !== day
  ) {
    return null;
  }
  // 与承保端统一使用北京时间的自然日，避免浏览器所在时区改变生日边界。
  const today = new Date(referenceDate.getTime() + 8 * 60 * 60 * 1000);
  let age = today.getUTCFullYear() - year;
  const mDiff = today.getUTCMonth() + 1 - month;
  if (mDiff < 0 || (mDiff === 0 && today.getUTCDate() < day)) {
    age -= 1;
  }
  return age >= 0 ? age : null;
}

export function parseAgeFromIdNo(idNo: string, referenceDate = new Date()): number | null {
  const cleaned = idNo.trim();
  if (!CN_ID_18_RE.test(cleaned)) return null;
  return parseAgeFromBirthDate(
    `${cleaned.slice(6, 10)}-${cleaned.slice(10, 12)}-${cleaned.slice(12, 14)}`,
    referenceDate,
  );
}

export function maskIdNoPreview(idNo: string): string {
  const cleaned = idNo.trim().toUpperCase();
  if (cleaned.length >= 12) {
    return `${cleaned.slice(0, 6)}${'*'.repeat(cleaned.length - 10)}${cleaned.slice(-4)}`;
  }
  if (cleaned.length >= 6) {
    return `${cleaned.slice(0, 2)}${'*'.repeat(cleaned.length - 4)}${cleaned.slice(-2)}`;
  }
  return cleaned;
}

export function buildManualUnderwritingPrefill(
  productName: string,
  abnormalItems: string[],
  note: string,
): string {
  const detailParts: string[] = [];
  if (abnormalItems.length > 0) {
    detailParts.push(`健康告知存在以下情况：${abnormalItems.join('；')}`);
  }
  if (note.trim()) {
    detailParts.push(`补充说明：${note.trim()}`);
  }
  const detail = detailParts.length > 0 ? `，${detailParts.join('，')}` : '，健康告知存在异常情况';
  return `我想申请《${productName}》的人工核保复议${detail}，请转人工客服协助处理。`;
}

export function validateApplicationPartyForm(
  form: ApplicationPartyForm,
  quotedAge?: unknown,
  guardianRequired = false,
  quotedGender?: unknown,
): string | null {
  const effective = syncSelfInsuredFields(form);

  if (effective.holderName.trim().length < 2) return '请填写投保人真实姓名（至少 2 个字）';
  if (!ID_NO_RE.test(effective.holderIdNo.trim())) {
    return '投保人证件号格式无效，请输入 6–24 位有效证件号';
  }
  if (!PHONE_RE.test(effective.holderPhone.trim().replace(/[\s-]+/g, ''))) {
    return '投保人手机号格式无效，请输入 11 位中国大陆手机号';
  }

  if (effective.insuredName.trim().length < 2) return '请填写被保人真实姓名（至少 2 个字）';
  if (!ID_NO_RE.test(effective.insuredIdNo.trim())) {
    return '被保人证件号格式无效，请输入 6–24 位有效证件号';
  }
  if (!PHONE_RE.test(effective.insuredPhone.trim().replace(/[\s-]+/g, ''))) {
    return '被保人联系电话格式无效，请输入 11 位中国大陆手机号';
  }

  const trimmedInsuredId = effective.insuredIdNo.trim();
  if (effective.relationToHolder !== 'self' &&
      effective.holderIdNo.trim().toUpperCase() === trimmedInsuredId.toUpperCase()) {
    return '为他人投保时，请分别填写投保人和被保人的证件号';
  }
  if (guardianRequired) {
    if (effective.relationToHolder !== 'child') return '请由父母或法定监护人投保';
    if (isStandardCnId18(effective.holderIdNo)) {
      const holderAge = parseAgeFromIdNo(effective.holderIdNo);
      if (holderAge === null) return '投保人身份证中的出生日期无效，请核对';
      if (holderAge < 18) return '本产品要求投保监护人年满 18 周岁';
    }
  }
  let resolvedAge: number | null = null;
  if (CN_ID_18_RE.test(trimmedInsuredId)) {
    resolvedAge = parseAgeFromIdNo(trimmedInsuredId);
    if (resolvedAge === null) {
      return '被保人 18 位身份证中的出生日期无效，请核对';
    }
  } else {
    if (!effective.insuredBirthDate.trim()) {
      return '非 18 位居民身份证请填写被保人出生日期以核对投保年龄';
    }
    resolvedAge = parseAgeFromBirthDate(effective.insuredBirthDate);
    if (resolvedAge === null) {
      return '被保人出生日期格式无效或晚于当前日期，请核对';
    }
  }

  if (typeof quotedAge !== 'number' || !Number.isInteger(quotedAge) || quotedAge < 0 || quotedAge > 105) {
    return '报价缺少有效的被保人年龄，请返回第 1 步重新试算';
  }
  if (resolvedAge !== quotedAge) {
    return `被保人实际周岁（${resolvedAge} 周岁）与第 1 步试算年龄（${quotedAge} 周岁）不一致，请核对或返回重新试算`;
  }

  if (quotedGender === 'male' || quotedGender === 'female') {
    const gender = parseGenderFromIdNo(trimmedInsuredId) ?? effective.insuredGender;
    if (!gender) return '非 18 位居民身份证请填写被保人性别以核对报价';
    if (gender !== quotedGender) return '被保人性别与试算性别不一致，请返回第 1 步重新试算保费';
  }

  if (effective.beneficiaryType === 'designated') {
    if (effective.beneficiaryName.trim().length < 2) return '请填写指定受益人姓名';
    if (!effective.beneficiaryRelation.trim()) return '请填写指定受益人与被保人关系';
    const ratioNum = Number(effective.beneficiaryRatio.trim());
    if (!Number.isInteger(ratioNum) || ratioNum < 1 || ratioNum > 100) {
      return '受益比例需为 1–100 的整数';
    }
  }

  return null;
}

export function formatCoveragePeriod(value: unknown): string {
  if (value === 'lifetime') return '终身';
  if (typeof value !== 'string') return '待核对';
  if (/^[1-9]\d?y$/.test(value)) return `${value.slice(0, -1)}年`;
  if (/^to_[1-9]\d?$/.test(value)) return `至${value.slice(3)}周岁`;
  return '待核对';
}

export function isPendingPlanOrder(
  order: Pick<OrderRecord, 'status' | 'items' | 'recommendation_snapshot'>,
  planId: string,
  itemId: string,
  productId: number,
): boolean {
  const item = order.items[0];
  const snapshot = order.recommendation_snapshot;
  if (order.status !== 'pending_payment' || order.items.length !== 1 || item?.product_id !== productId) {
    return false;
  }
  const sources = [item, snapshot];
  return sources.some((source) => source?.plan_id === planId && source.plan_item_id === itemId)
    && sources.every((source) =>
      (source?.plan_id == null || source.plan_id === planId)
      && (source?.plan_item_id == null || source.plan_item_id === itemId),
    );
}

export function buildOrderCreatePayload(input: {
  quoteId: string;
  planId?: string | null;
  planItemId?: string | null;
  clientRequestId?: string | null;
  disclosuresAccepted: boolean;
  healthAbnormal: boolean | null;
  abnormalItems: string[];
  healthNote: string;
  form: ApplicationPartyForm;
}): OrderCreatePayload {
  const synced = syncSelfInsuredFields(input.form);
  const beneficiary: BeneficiaryPayload =
    synced.beneficiaryType === 'designated'
      ? {
          type: 'designated',
          name: synced.beneficiaryName.trim(),
          relation: synced.beneficiaryRelation.trim(),
          ratio: Number(synced.beneficiaryRatio.trim() || '100'),
        }
      : { type: 'legal' };

  return {
    quote_id: input.quoteId,
    plan_id: input.planId || undefined,
    plan_item_id: input.planItemId || undefined,
    client_request_id: input.clientRequestId || undefined,
    disclosures_accepted: input.disclosuresAccepted,
    health_disclosure: input.healthAbnormal === null ? undefined : {
      has_abnormal: input.healthAbnormal,
      abnormal_items: input.healthAbnormal ? input.abnormalItems : [],
      note: input.healthAbnormal && input.healthNote.trim() ? input.healthNote.trim() : undefined,
    },
    holder: {
      name: synced.holderName.trim(),
      id_no: synced.holderIdNo.trim().toUpperCase(),
      phone: synced.holderPhone.trim().replace(/[\s-]+/g, ''),
    },
    insured: {
      relation_to_holder: synced.relationToHolder,
      name: synced.insuredName.trim(),
      id_no: synced.insuredIdNo.trim().toUpperCase(),
      phone: synced.insuredPhone.trim().replace(/[\s-]+/g, ''),
      birth_date:
        !isStandardCnId18(synced.insuredIdNo) && synced.insuredBirthDate.trim()
          ? synced.insuredBirthDate.trim()
          : undefined,
      ...(!isStandardCnId18(synced.insuredIdNo) && synced.insuredGender
        ? { gender: synced.insuredGender } : {}),
    },
    beneficiary,
  };
}
