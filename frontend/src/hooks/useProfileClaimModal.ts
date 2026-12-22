import { useCallback, useMemo, useRef, useState } from 'react';

import { incidentPayload } from '../advisorState';
import { ApiError, createClaim, getPolicy, listPoliciesPage } from '../api';
import { validateClaimDraft } from '../profileState';
import { makeClientRequestId } from '../requestId';
import type { PolicyRecord } from '../types';

export function useProfileClaimModal(options: {
  accessToken: string;
  onSessionExpired: () => void;
  onClaimCreated: () => Promise<void>;
}) {
  const { accessToken, onSessionExpired, onClaimCreated } = options;

  const [policyOptionsSource, setPolicyOptionsSource] = useState<PolicyRecord[]>([]);
  const [claimModalOpen, setClaimModalOpen] = useState(false);
  const [claimPolicyId, setClaimPolicyId] = useState('');
  const [claimAmount, setClaimAmount] = useState('');
  const [claimDescription, setClaimDescription] = useState('');
  const [incidentTime, setIncidentTime] = useState('');
  const [claimFormError, setClaimFormError] = useState<string | null>(null);
  const [submittingClaim, setSubmittingClaim] = useState(false);

  const [optionsPage, setOptionsPage] = useState(1);
  const [optionsLoading, setOptionsLoading] = useState(false);
  const [optionsError, setOptionsError] = useState(false);
  const [moreOptions, setMoreOptions] = useState(false);

  const claimRequestId = useRef('');
  const optionsAbort = useRef<AbortController | null>(null);

  const activePolicies = useMemo(
    () => policyOptionsSource.filter((policy) => policy.status.toLowerCase() === 'active'),
    [policyOptionsSource],
  );
  const claimPolicies = useMemo(
    () => [
      ...activePolicies,
      ...policyOptionsSource.filter((policy) => policy.status === 'expired' && policy.expires_at),
    ],
    [activePolicies, policyOptionsSource],
  );

  const abortClaimOptions = useCallback(() => {
    optionsAbort.current?.abort();
  }, []);

  const loadOptions = useCallback(
    async (pageNumber: number, preferred?: string) => {
      optionsAbort.current?.abort();
      const controller = new AbortController();
      optionsAbort.current = controller;
      setOptionsLoading(true);
      setOptionsError(false);
      setOptionsPage(pageNumber);
      try {
        const result = await listPoliciesPage(
          accessToken,
          { page: pageNumber, page_size: 20 },
          controller.signal,
        );
        const items = [...result.items];
        if (preferred && !items.some((item) => item.id === preferred)) {
          items.unshift(await getPolicy(accessToken, preferred, controller.signal));
        }
        if (controller.signal.aborted) return;
        setMoreOptions(result.total > pageNumber * result.page_size);
        setPolicyOptionsSource((previous) => {
          const combined = pageNumber === 1 ? items : [...previous, ...items];
          return [...new Map(combined.map((policy) => [policy.id, policy])).values()];
        });
        const eligible =
          items.find((policy) => policy.status === 'active') ??
          items.find((policy) => policy.status === 'expired' && policy.expires_at);
        setClaimPolicyId((current) => current || eligible?.id || '');
      } catch (reason) {
        if (controller.signal.aborted) return;
        if (reason instanceof ApiError && reason.status === 401) onSessionExpired();
        else setOptionsError(true);
      } finally {
        if (!controller.signal.aborted) setOptionsLoading(false);
      }
    },
    [accessToken, onSessionExpired],
  );

  const openClaimModal = useCallback(
    async (preferredPolicyId?: string) => {
      claimRequestId.current = makeClientRequestId();
      setClaimAmount('');
      setClaimDescription('');
      setIncidentTime('');
      setClaimFormError(null);
      setClaimPolicyId(preferredPolicyId ?? '');
      setPolicyOptionsSource([]);
      setMoreOptions(false);
      setClaimModalOpen(true);
      await loadOptions(1, preferredPolicyId);
    },
    [loadOptions],
  );

  const handleSubmitClaim = useCallback(async () => {
    if (submittingClaim || !claimPolicies.some((policy) => policy.id === claimPolicyId)) return;
    if (
      !incidentTime &&
      claimPolicies.find((policy) => policy.id === claimPolicyId)?.status === 'expired'
    ) {
      setClaimFormError('补报已到期保单时，请填写保障期内的出险时间');
      return;
    }
    const validated = validateClaimDraft({
      policyId: claimPolicyId,
      amount: claimAmount,
      description: claimDescription,
    });
    if (validated.error) {
      setClaimFormError(validated.error);
      return;
    }

    setSubmittingClaim(true);
    setClaimFormError(null);
    try {
      await createClaim(accessToken, {
        client_request_id: claimRequestId.current,
        policy_id: claimPolicyId,
        incident_at: incidentPayload(incidentTime),
        amount: validated.amount,
        description: validated.description,
      });
      setClaimModalOpen(false);
      await onClaimCreated();
    } catch (reason) {
      if (reason instanceof ApiError && reason.status === 401) {
        onSessionExpired();
        return;
      }
      setClaimFormError(reason instanceof Error ? reason.message : '提交理赔申请失败');
    } finally {
      setSubmittingClaim(false);
    }
  }, [
    accessToken,
    claimAmount,
    claimDescription,
    claimPolicies,
    claimPolicyId,
    incidentTime,
    onClaimCreated,
    onSessionExpired,
    submittingClaim,
  ]);

  const policyPicker = useMemo(
    () => ({
      loading: optionsLoading,
      failed: optionsError,
      more: moreOptions,
      load: () =>
        loadOptions(
          optionsError ? optionsPage : optionsPage + 1,
          optionsError && optionsPage === 1 ? claimPolicyId || undefined : undefined,
        ),
    }),
    [claimPolicyId, loadOptions, moreOptions, optionsError, optionsLoading, optionsPage],
  );

  return {
    claimPolicies,
    policyPicker,
    claimModalOpen,
    setClaimModalOpen,
    claimPolicyId,
    setClaimPolicyId,
    claimAmount,
    setClaimAmount,
    claimDescription,
    setClaimDescription,
    incidentTime,
    setIncidentTime,
    claimFormError,
    setClaimFormError,
    submittingClaim,
    openClaimModal,
    handleSubmitClaim,
    abortClaimOptions,
  };
}
