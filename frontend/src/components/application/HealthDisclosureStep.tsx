import { CustomerServiceOutlined } from '@ant-design/icons';
import { Alert, Button, Checkbox, Input, Radio } from 'antd';

import { HEALTH_DISCLOSURE_QUESTIONS } from '../../applicationState';

interface HealthDisclosureStepProps {
  healthAbnormal: boolean | null;
  abnormalItems: string[];
  healthNote: string;
  onHealthAbnormalChange: (abnormal: boolean) => void;
  onAbnormalItemsChange: (items: string[]) => void;
  onHealthNoteChange: (note: string) => void;
  onGoManualUnderwriting: () => void;
}

export function HealthDisclosureStep({
  healthAbnormal,
  abnormalItems,
  healthNote,
  onHealthAbnormalChange,
  onAbnormalItemsChange,
  onHealthNoteChange,
  onGoManualUnderwriting,
}: HealthDisclosureStepProps) {
  return (
    <div className="application-health-section">
      <p>请确认被保人是否存在以下任一情况，请按实际情况如实回答：</p>
      <ul className="application-health-questions">
        {HEALTH_DISCLOSURE_QUESTIONS.map((q) => (
          <li key={q}>{q}</li>
        ))}
      </ul>
      <Radio.Group
        value={healthAbnormal}
        onChange={(event) => onHealthAbnormalChange(Boolean(event.target.value))}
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
            onChange={(vals) => onAbnormalItemsChange(vals.map(String))}
            className="application-abnormal-checks"
          />
          <Input.TextArea
            value={healthNote}
            onChange={(event) => onHealthNoteChange(event.target.value)}
            placeholder="补充说明（可选，例如确诊时间、目前复查或控制情况）"
            maxLength={300}
            autoSize={{ minRows: 2, maxRows: 4 }}
          />
          <div>
            <Button type="primary" icon={<CustomerServiceOutlined />} onClick={onGoManualUnderwriting}>
              转人工核保复议
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
