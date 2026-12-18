import { Alert, Input, Radio, Select, Tag } from 'antd';

import {
  RELATION_OPTIONS,
  type ApplicationPartyForm,
} from '../../applicationState';
import type { PremiumQuote } from '../../types';

interface PartyInfoStepProps {
  partyForm: ApplicationPartyForm;
  quote: PremiumQuote | null;
  needsManualBirthDate: boolean;
  quotedAge: unknown;
  idGender: 'male' | 'female' | null;
  requiresGender: boolean;
  parsedIdAge: number | null;
  idAgeMismatch: boolean;
  onUpdatePartyForm: (patch: Partial<ApplicationPartyForm>) => void;
}

export function PartyInfoStep({
  partyForm,
  quote,
  needsManualBirthDate,
  quotedAge,
  idGender,
  requiresGender,
  parsedIdAge,
  idAgeMismatch,
  onUpdatePartyForm,
}: PartyInfoStepProps) {
  return (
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
              onChange={(e) => onUpdatePartyForm({ holderName: e.target.value })}
            />
          </label>
          <label className="pricing-field">
            <span className="pricing-field__label">投保人证件号 <span aria-hidden="true">*</span></span>
            <Input
              value={partyForm.holderIdNo}
              placeholder={quote?.guardian_required ? '监护人须满18周岁，其他证件转人工核实' : '18位身份证号或6-24位证件号'}
              onChange={(e) => onUpdatePartyForm({ holderIdNo: e.target.value })}
            />
          </label>
          <label className="pricing-field">
            <span className="pricing-field__label">投保人手机号 <span aria-hidden="true">*</span></span>
            <Input
              value={partyForm.holderPhone}
              placeholder="请输入11位手机号"
              onChange={(e) => onUpdatePartyForm({ holderPhone: e.target.value })}
            />
          </label>
          <label className="pricing-field">
            <span className="pricing-field__label">被保人与投保人关系 <span aria-hidden="true">*</span></span>
            <Select
              value={partyForm.relationToHolder}
              disabled={quote?.guardian_required}
              options={quote?.guardian_required ? [{ value: 'child', label: '子女或被监护人' }] : RELATION_OPTIONS.map((opt) => ({
                value: opt.value,
                label: opt.label,
              }))}
              onChange={(next) => onUpdatePartyForm({ relationToHolder: next })}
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
              onChange={(e) => onUpdatePartyForm({ insuredName: e.target.value })}
            />
          </label>
          <label className="pricing-field">
            <span className="pricing-field__label">被保人证件号 <span aria-hidden="true">*</span></span>
            <Input
              value={partyForm.insuredIdNo}
              disabled={partyForm.relationToHolder === 'self'}
              placeholder="18位身份证号或6-24位证件号"
              onChange={(e) => onUpdatePartyForm({ insuredIdNo: e.target.value })}
            />
          </label>
          <label className="pricing-field">
            <span className="pricing-field__label">被保人联系电话 <span aria-hidden="true">*</span></span>
            <Input
              value={partyForm.insuredPhone}
              disabled={partyForm.relationToHolder === 'self'}
              placeholder="请输入11位手机号"
              onChange={(e) => onUpdatePartyForm({ insuredPhone: e.target.value })}
            />
          </label>
          {needsManualBirthDate ? (
            <label className="pricing-field">
              <span className="pricing-field__label">被保人出生日期 <span aria-hidden="true">*</span></span>
              <Input
                type="date"
                value={partyForm.insuredBirthDate}
                onChange={(e) => onUpdatePartyForm({ insuredBirthDate: e.target.value })}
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
                onChange={(value) => onUpdatePartyForm({ insuredGender: value })}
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
          onChange={(e) => onUpdatePartyForm({ beneficiaryType: e.target.value })}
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
                onChange={(e) => onUpdatePartyForm({ beneficiaryName: e.target.value })}
              />
            </label>
            <label className="pricing-field">
              <span className="pricing-field__label">与被保人关系 <span aria-hidden="true">*</span></span>
              <Input
                value={partyForm.beneficiaryRelation}
                placeholder="例如：配偶 / 子女 / 父母"
                onChange={(e) => onUpdatePartyForm({ beneficiaryRelation: e.target.value })}
              />
            </label>
            <label className="pricing-field">
              <span className="pricing-field__label">受益比例（%） <span aria-hidden="true">*</span></span>
              <Input
                value={partyForm.beneficiaryRatio}
                placeholder="1-100"
                onChange={(e) => onUpdatePartyForm({ beneficiaryRatio: e.target.value })}
              />
            </label>
          </div>
        ) : null}
      </div>
    </div>
  );
}
