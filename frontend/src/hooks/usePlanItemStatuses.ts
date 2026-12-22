import { useEffect, useMemo, useState } from 'react';

import { getInsurancePlan } from '../api';
import {
  collectPlanIds,
  isAbortError,
  isUnauthorized,
  mergePlanItemStatuses,
  type ProductPlanStatus,
} from '../components/advisor/advisorFormatters';
import type { ChatInterrupt, ChatMessage } from '../types';

export function usePlanItemStatuses(options: {
  accessToken: string;
  messages: ChatMessage[];
  visibleInterrupt: ChatInterrupt | null;
  onSessionExpired: () => void;
}): Record<string, ProductPlanStatus> {
  const { accessToken, messages, visibleInterrupt, onSessionExpired } = options;
  const [planItemStatuses, setPlanItemStatuses] = useState<Record<string, ProductPlanStatus>>({});

  const planIdsKey = useMemo(
    () => collectPlanIds(messages, visibleInterrupt).join('|'),
    [messages, visibleInterrupt],
  );

  useEffect(() => {
    const planIds = planIdsKey ? planIdsKey.split('|') : [];
    if (planIds.length === 0) {
      setPlanItemStatuses({});
      return;
    }

    const controller = new AbortController();
    async function refreshPlanItemStatuses() {
      try {
        const plans = await Promise.all(
          planIds.map((planId) => getInsurancePlan(accessToken, planId, controller.signal)),
        );
        if (!controller.signal.aborted) {
          setPlanItemStatuses(mergePlanItemStatuses(plans));
        }
      } catch (reason) {
        if (isAbortError(reason) || controller.signal.aborted) return;
        if (isUnauthorized(reason)) {
          onSessionExpired();
        }
      }
    }

    void refreshPlanItemStatuses();
    return () => {
      controller.abort();
    };
  }, [accessToken, onSessionExpired, planIdsKey]);

  return planItemStatuses;
}
