import { Typography } from 'antd';

import { formatAgentTicketTime } from '../../agentTicketState';
import type { AgentAuditLogRecord } from '../../types';

const { Text } = Typography;

interface AgentAuditTrailProps {
  logs: AgentAuditLogRecord[];
}

function stateStatus(state: Record<string, unknown> | null): string | null {
  const status = state?.status;
  return typeof status === 'string' && status ? status : null;
}

export function AgentAuditTrail({ logs }: AgentAuditTrailProps) {
  if (logs.length === 0) return null;
  return (
    <div className="agent-audit-trail">
      <h4>操作审计记录</h4>
      <ul>
        {logs.map((entry) => {
          const fromStatus = stateStatus(entry.before_state);
          const toStatus = stateStatus(entry.after_state);
          const operatorLabel = entry.operator_name || entry.operator_type || 'system';
          const statusChange =
            fromStatus || toStatus
              ? `${fromStatus ?? '—'} → ${toStatus ?? '—'}`
              : entry.action;

          return (
            <li key={entry.id}>
              <div className="agent-audit-trail__meta">
                <Text strong>{operatorLabel}</Text>
                <span>{statusChange}</span>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {formatAgentTicketTime(entry.created_at)}
                </Text>
              </div>
              {entry.note ? <p className="agent-audit-trail__note">{entry.note}</p> : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
