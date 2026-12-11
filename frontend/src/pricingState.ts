import type {
  PricingField,
  PricingFieldOption,
  PricingMode,
  PricingSchema,
} from './types';

const PRICING_MODE_META: Record<PricingMode, { label: string; color: string }> = {
  table: { label: '费率表精准试算', color: 'green' },
  mock_adapter: { label: '保司规则试算', color: 'blue' },
  demo_formula: { label: '参考公式估算', color: 'gold' },
  insurer_api: { label: '保司实时接口', color: 'cyan' },
  local_fallback: { label: '本地兜底试算', color: 'default' },
};

export function pricingModeMeta(mode: string | null | undefined): { label: string; color: string } {
  const key = (mode ?? '').trim() as PricingMode;
  return PRICING_MODE_META[key] ?? { label: '动态试算', color: 'default' };
}

export function formatMoneyOptionLabel(amount: number): string {
  if (amount === 0) return '0 元';
  if (amount >= 10000 && amount % 10000 === 0) {
    return `${amount / 10000} 万元`;
  }
  return `${amount.toLocaleString('zh-CN')} 元`;
}

export function formatQuoteCurrency(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  const num = Number(value);
  if (!Number.isFinite(num)) return String(value);
  return `¥${num.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function resolvePricingFieldOptions(
  field: PricingField,
  planOptions: PricingFieldOption[],
): PricingFieldOption[] {
  if (field.options_ref === 'plan_options') {
    return planOptions;
  }
  const rawOptions = Array.isArray(field.options) ? field.options : [];
  return rawOptions.map((item) => {
    if (item && typeof item === 'object' && 'value' in item) {
      const record = item as Record<string, unknown>;
      return {
        value: record.value as string | number,
        label: String(record.label ?? record.value),
        description: typeof record.description === 'string' ? record.description : null,
      };
    }
    if (typeof item === 'number') {
      return {
        value: item,
        label: field.type === 'money' ? formatMoneyOptionLabel(item) : String(item),
      };
    }
    return {
      value: String(item),
      label: String(item),
    };
  });
}

function readProfileAge(profile: Record<string, unknown>): number | null {
  for (const key of ['age', 'insured_age', '年龄', '被保人年龄']) {
    const raw = profile[key];
    if (typeof raw === 'number' && Number.isInteger(raw)) return raw;
    if (typeof raw === 'string') {
      const match = raw.trim().match(/^(\d{1,3})/);
      if (match) return Number(match[1]);
    }
  }
  return null;
}

function readProfileGender(profile: Record<string, unknown>): 'male' | 'female' | null {
  for (const key of ['gender', 'sex', '性别', '被保人性别']) {
    const raw = profile[key];
    if (typeof raw !== 'string') continue;
    const text = raw.trim().toLowerCase();
    if (text === 'male' || text === 'm' || text === '男' || text === '男性') return 'male';
    if (text === 'female' || text === 'f' || text === '女' || text === '女性') return 'female';
  }
  return null;
}

function readProfileSocialSecurity(profile: Record<string, unknown>): 'yes' | 'no' | null {
  for (const key of ['social_security', 'has_social_security', '社保', '是否有社保', '医保']) {
    const raw = profile[key];
    if (typeof raw === 'boolean') return raw ? 'yes' : 'no';
    if (typeof raw !== 'string') continue;
    const text = raw.trim().toLowerCase();
    if (text === 'yes' || text === 'true' || text === '有' || text === '有社保') return 'yes';
    if (text === 'no' || text === 'false' || text === '无' || text === '无社保') return 'no';
  }
  return null;
}

export function buildInitialPricingAnswers(
  schema: PricingSchema,
  insuredProfile?: Record<string, unknown> | null,
): { answers: Record<string, unknown>; prefilledLabels: string[] } {
  const answers: Record<string, unknown> = { ...(schema.default_answers ?? {}) };
  const prefilledLabels: string[] = [];
  const profile = insuredProfile && typeof insuredProfile === 'object' ? insuredProfile : null;

  for (const field of schema.fields) {
    if (answers[field.key] === undefined) {
      const options = resolvePricingFieldOptions(field, schema.plan_options);
      if (field.default !== undefined) {
        answers[field.key] = field.default;
      } else if (options.length > 0) {
        answers[field.key] = options[0].value;
      }
    }

    if (!profile) continue;

    if (field.key === 'insured.age' && field.type === 'integer') {
      const age = readProfileAge(profile);
      if (
        age !== null &&
        (field.min === null || field.min === undefined || age >= field.min) &&
        (field.max === null || field.max === undefined || age <= field.max)
      ) {
        answers[field.key] = age;
        prefilledLabels.push(field.label);
      }
    } else if (field.key === 'insured.gender') {
      const gender = readProfileGender(profile);
      const options = resolvePricingFieldOptions(field, schema.plan_options);
      const matched = gender ? options.find((opt) => String(opt.value) === gender) : undefined;
      if (matched) {
        answers[field.key] = matched.value;
        prefilledLabels.push(field.label);
      }
    } else if (field.key === 'insured.social_security') {
      const ss = readProfileSocialSecurity(profile);
      const options = resolvePricingFieldOptions(field, schema.plan_options);
      const matched = ss ? options.find((opt) => String(opt.value) === ss) : undefined;
      if (matched) {
        answers[field.key] = matched.value;
        prefilledLabels.push(field.label);
      }
    }
  }

  return { answers, prefilledLabels };
}

export function validatePricingAnswers(
  schema: PricingSchema,
  answers: Record<string, unknown>,
): string | null {
  for (const field of schema.fields) {
    const raw = answers[field.key];
    const missing = raw === undefined || raw === null || (typeof raw === 'string' && !raw.trim());
    if (missing) {
      if (field.required) return `请填写或选择「${field.label}」`;
      continue;
    }
    if (field.type === 'integer') {
      const num = Number(raw);
      if (!Number.isInteger(num)) return `「${field.label}」必须为整数`;
      if (field.min !== null && field.min !== undefined && num < field.min) {
        return `「${field.label}」不能小于 ${field.min}`;
      }
      if (field.max !== null && field.max !== undefined && num > field.max) {
        return `「${field.label}」不能大于 ${field.max}`;
      }
    }
  }
  return null;
}
