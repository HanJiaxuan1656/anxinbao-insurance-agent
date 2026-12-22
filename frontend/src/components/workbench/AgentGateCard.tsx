import { SafetyCertificateOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Input, Typography } from 'antd';

const { Text } = Typography;

interface AgentGateCardProps {
  keyInput: string;
  gateError: string | null;
  roleNotice?: string | null;
  loading: boolean;
  onKeyInputChange: (value: string) => void;
  onEnter: () => void;
}

export function AgentGateCard({
  keyInput,
  gateError,
  roleNotice,
  loading,
  onKeyInputChange,
  onEnter,
}: AgentGateCardProps) {
  return (
    <Card
      className="agent-gate"
      title={
        <span>
          <SafetyCertificateOutlined /> 工作台身份验证
        </span>
      }
    >
      <div className="agent-gate__form">
        {roleNotice ? <Alert type="info" message={roleNotice} showIcon /> : null}
        {gateError ? <Alert type="error" message={gateError} showIcon /> : null}
        <Input.Password
          value={keyInput}
          autoFocus
          placeholder="请输入 AGENT_TICKET_KEY"
          onChange={(event) => onKeyInputChange(event.target.value)}
          onPressEnter={onEnter}
        />
        <Button
          type="primary"
          block
          loading={loading}
          onClick={onEnter}
        >
          进入工作台
        </Button>
        <Text type="secondary" style={{ fontSize: 12 }}>
          支持使用具备客服或管理员角色（agent / admin）的登录态免密进入，或填写工作人员提供的共享密钥。密钥仅在当前标签页保留。
        </Text>
      </div>
    </Card>
  );
}
