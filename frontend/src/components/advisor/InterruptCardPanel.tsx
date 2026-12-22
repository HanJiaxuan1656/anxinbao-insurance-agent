import { Input, Modal } from 'antd';

import { isClaimInterrupt, isHandoffInterrupt } from '../../advisorState';
import type {
  ChatInterrupt,
  ClaimCreatePayload,
  HandoffTicketDraft,
} from '../../types';
import type { ApplyProductTarget, ProductPlanStatus } from './advisorFormatters';
import { ClaimConfirmCard } from './ClaimConfirmCard';
import { HandoffConfirmCard } from './HandoffConfirmCard';
import { PlanInterruptCard } from './PlanInterruptCard';

interface InterruptCardPanelProps {
  interrupt: ChatInterrupt;
  accessToken: string;
  sending: boolean;
  planItemStatuses: Record<string, ProductPlanStatus>;
  rejectReasonOpen: boolean;
  rejectReason: string;
  onChangeRejectReasonOpen: (open: boolean) => void;
  onChangeRejectReason: (reason: string) => void;
  onSubmitDecision: (
    action: 'approve' | 'reject' | 'discard',
    reason?: string,
    handoffPayload?: HandoffTicketDraft,
    claimPayload?: ClaimCreatePayload,
  ) => void;
  onSessionExpired: () => void;
  onApplyProduct: (target: ApplyProductTarget) => void;
}

export function InterruptCardPanel({
  interrupt,
  accessToken,
  sending,
  planItemStatuses,
  rejectReasonOpen,
  rejectReason,
  onChangeRejectReasonOpen,
  onChangeRejectReason,
  onSubmitDecision,
  onSessionExpired,
  onApplyProduct,
}: InterruptCardPanelProps) {
  return (
    <>
      {isHandoffInterrupt(interrupt) ? (
        <HandoffConfirmCard
          key={`handoff-${interrupt.draft_id ?? 'draft'}`}
          interrupt={interrupt}
          loading={sending}
          onApprove={(payload) => onSubmitDecision('approve', undefined, payload)}
          onDiscard={() => onSubmitDecision('discard')}
        />
      ) : isClaimInterrupt(interrupt) ? (
        <ClaimConfirmCard
          key={`claim-${interrupt.draft_id ?? 'draft'}`}
          accessToken={accessToken}
          interrupt={interrupt}
          loading={sending}
          onSessionExpired={onSessionExpired}
          onApprove={(payload) => onSubmitDecision('approve', undefined, undefined, payload)}
          onDiscard={() => onSubmitDecision('discard')}
        />
      ) : (
        <PlanInterruptCard
          interrupt={interrupt}
          loading={sending}
          onApprove={() => onSubmitDecision('approve')}
          onReject={() => {
            onChangeRejectReason('');
            onChangeRejectReasonOpen(true);
          }}
          onDiscard={() => onSubmitDecision('discard')}
          onApplyProduct={onApplyProduct}
          planItemStatuses={planItemStatuses}
        />
      )}
      <Modal
        open={rejectReasonOpen}
        title="继续调整方案"
        okText="提交"
        cancelText="返回"
        okButtonProps={{ disabled: !rejectReason.trim() }}
        onOk={() => {
          onChangeRejectReasonOpen(false);
          onSubmitDecision('reject', rejectReason);
        }}
        onCancel={() => onChangeRejectReasonOpen(false)}
      >
        <Input.TextArea
          value={rejectReason}
          autoSize={{ minRows: 3, maxRows: 5 }}
          maxLength={200}
          showCount
          placeholder="请填写调整方向，例如：预算降到 2000 元以内，或换成不含轻症责任的方案"
          onChange={(event) => onChangeRejectReason(event.target.value)}
        />
      </Modal>
    </>
  );
}
