import { SafetyCertificateOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Input, Typography } from 'antd';

const { Text } = Typography;

interface AgentGateCardProps {
  keyInput: string;
  gateError: string | null;
  loading: boolean;
  onKeyInputChange: (value: string) => void;
  onEnter: () => void;
}

export function AgentGateCard({
  keyInput,
  gateError,
  loading,
  onKeyInputChange,
  onEnter,
}: AgentGateCardProps) {
  return (
    <Card
      className="agent-gate"
      title={
        <span>
          <SafetyCertificateOutlined /> 输入客服工作台密钥
        </span>
      }
    >
      <div className="agent-gate__form">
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
          请填写工作人员提供的工作台密钥。密钥仅在当前标签页保留，关闭标签页后需重新输入。
        </Text>
      </div>
    </Card>
  );
}
