import type { HandoffDecision, HandoffInterrupt, PlanDecisionAction } from './types';

export const LEGACY_HANDOFF_NOTICE = '这张转人工卡片缺少有效版本信息，请发送新消息重新生成后再确认。';

export function hasHandoffDraftVersion(
  interrupt: HandoffInterrupt | null,
): interrupt is HandoffInterrupt & { draft_id: string } {
  return typeof interrupt?.draft_id === 'string' && /^[a-f0-9]{32}$/i.test(interrupt.draft_id);
}

export function buildHandoffDecision(
  interrupt: HandoffInterrupt | null,
  action: PlanDecisionAction,
  feedback?: string,
): HandoffDecision {
  if (!hasHandoffDraftVersion(interrupt)) throw new Error(LEGACY_HANDOFF_NOTICE);
  if (!interrupt.actions.includes(action)) {
    throw new Error('当前工单不支持此操作，请刷新后重试。');
  }
  const base = { type: 'human_handoff_confirmation' as const, draft_id: interrupt.draft_id };
  if (action === 'reject') {
    const trimmed = feedback?.trim();
    if (!trimmed) throw new Error('请填写需要修改的工单信息。');
    return { ...base, action, feedback: trimmed };
  }
  return { ...base, action };
}
