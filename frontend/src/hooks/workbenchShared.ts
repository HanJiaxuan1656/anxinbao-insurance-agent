import { ApiError } from '../api';
import type { AgentTicketStatus, ClaimStatus } from '../types';

export type WorkbenchTab = 'tickets' | 'claims';
export type WorkbenchAuthMode = 'rbac' | 'key' | 'none';
export type TicketStatusFilter = AgentTicketStatus | 'all';
export type ClaimStatusFilter = ClaimStatus | 'all';

export function isStaffRole(role: string | undefined): boolean {
  return role === 'agent' || role === 'admin';
}

export function gateErrorMessage(
  reason: unknown,
  fallback: string,
  authMode: WorkbenchAuthMode,
): { isGate: boolean; expiredSession: boolean; text: string } {
  if (reason instanceof ApiError && reason.status === 401) {
    if (authMode === 'rbac') {
      return {
        isGate: true,
        expiredSession: true,
        text: '当前登录态已失效，请重新登录工作人员账号或输入工作台密钥',
      };
    }
    return {
      isGate: true,
      expiredSession: false,
      text: '密钥无效或已失效，请重新输入',
    };
  }
  if (reason instanceof ApiError && (reason.status === 403 || reason.status === 503)) {
    return {
      isGate: true,
      expiredSession: false,
      text:
        reason.status === 403
          ? '当前账号无权访问客服与理赔工作台（需要 agent 或 admin 角色）'
          : '服务端未配置 AGENT_TICKET_KEY，共享密钥入口已禁用',
    };
  }
  return {
    isGate: false,
    expiredSession: false,
    text: reason instanceof ApiError ? reason.message : fallback,
  };
}
