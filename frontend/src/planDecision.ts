import type { PlanDecision, PlanDecisionAction, PlanInterrupt } from './types';

export const LEGACY_DRAFT_NOTICE = '这张方案卡片缺少版本信息，请发送新消息重新生成后再确认。';

export function hasDraftVersion(
  interrupt: PlanInterrupt | null,
): interrupt is PlanInterrupt & { draft_id: string } {
  return typeof interrupt?.draft_id === 'string' && interrupt.draft_id.trim().length > 0;
}

export function buildPlanDecision(
  interrupt: PlanInterrupt | null,
  action: PlanDecisionAction,
  reason?: string,
): PlanDecision {
  if (!hasDraftVersion(interrupt)) {
    throw new Error(LEGACY_DRAFT_NOTICE);
  }
  if (!interrupt.action.includes(action)) {
    throw new Error('当前方案不支持此操作，请刷新后重试。');
  }
  return action === 'reject'
    ? { action, draft_id: interrupt.draft_id, reject_reason: reason?.trim() || '未填写调整方向' }
    : { action, draft_id: interrupt.draft_id };
}
