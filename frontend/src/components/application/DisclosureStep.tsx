import { Checkbox } from 'antd';

import { CUSTOMER_DISCLOSURES } from '../../applicationState';

interface DisclosureStepProps {
  accepted: boolean;
  onChange: (checked: boolean) => void;
}

export function DisclosureStep({ accepted, onChange }: DisclosureStepProps) {
  return (
    <div className="application-disclosure-list">
      {CUSTOMER_DISCLOSURES.map((item) => (
        <div key={item.title} className="application-disclosure-item">
          <strong>{item.title}</strong>
          <p>{item.detail}</p>
        </div>
      ))}
      <Checkbox
        checked={accepted}
        onChange={(event) => onChange(event.target.checked)}
      >
        我已仔细阅读并充分理解以上客户告知、保险条款及演示说明，确认继续投保
      </Checkbox>
    </div>
  );
}
