export type InsuranceCategory = 'medical' | 'critical_illness' | 'life' | 'accident';

export interface Product {
  id: number;
  name: string;
  clause_name: string;
  category: InsuranceCategory;
  insurer: string;
  image_url: string | null;
  description: string | null;
  min_premium: number | null;
  max_premium: number | null;
  target_group: string | null;
  highlights: string[] | null;
  status: string;
}

export interface UserSummary {
  id: number;
  username: string;
  email: string;
  displayName: string | null;
}

export interface AuthSession {
  user: UserSummary;
}

export interface ChatThread {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface ChatMessage {
  role: 'user' | 'assistant';
  content: string;
  additionalInfo?: AdditionalInfo[];
  additional_info?: unknown;
}

export interface ChatHistory {
  thread_id: string;
  messages: ChatMessage[];
  interrupt: ChatInterrupt | null;
  additional_info?: unknown;
}

export interface PlanInterrupt {
  type?: 'plan_confirmation';
  // Older saved conversations may contain cards created before draft versioning.
  draft_id?: string;
  plan: unknown;
  confirm_info: string;
  action: Array<'approve' | 'reject' | 'discard'>;
}

export type PlanDecisionAction = PlanInterrupt['action'][number];

export type PlanDecision =
  | { type?: 'plan_confirmation'; action: 'approve' | 'discard'; draft_id: string }
  | { type?: 'plan_confirmation'; action: 'reject'; draft_id: string; reject_reason: string };

export interface HandoffTicketDetails {
  category: string;
  reason: string;
  contact_name?: string | null;
  contact_phone?: string | null;
  policy_no?: string | null;
  preferred_time?: string | null;
}

export interface HandoffTicketRead extends HandoffTicketDetails {
  id: string;
  thread_id: string;
  status: 'open' | 'in_progress' | 'resolved' | 'closed' | string;
  created_at: string;
  updated_at: string;
}

export type OperatorTicketStatus =
  | 'open' | 'in_progress' | 'resolved' | 'closed' | 'withdrawn' | 'pending_representative';

export type OperatorTicketOutcome =
  | 'contact_no_answer'
  | 'follow_up_needed'
  | 'user_withdrew'
  | 'issue_resolved'
  | 'representative_requested';

export interface OperatorTicketEvent {
  id: string;
  outcome: OperatorTicketOutcome;
  note: string | null;
  follow_up_at: string | null;
  created_at: string;
}

export interface OperatorHandoffTicket extends HandoffTicketDetails {
  id: string;
  thread_id: string;
  status: OperatorTicketStatus;
  created_at: string;
  updated_at: string;
  events: OperatorTicketEvent[];
}

export interface HandoffInterrupt {
  type: 'human_handoff_confirmation';
  // Keep old history readable, but disable decisions without a valid version.
  draft_id?: string;
  ticket: HandoffTicketDetails;
  confirm_info: string;
  actions: PlanDecisionAction[];
}

export type HandoffDecision =
  | { type: 'human_handoff_confirmation'; action: 'approve' | 'discard'; draft_id: string }
  | { type: 'human_handoff_confirmation'; action: 'reject'; draft_id: string; feedback: string };

export type ChatInterrupt = PlanInterrupt | HandoffInterrupt;
export type ChatDecision = PlanDecision | HandoffDecision;

export interface ClauseSource {
  source_id: string;
  clause_name?: string | null;
  document_name?: string | null;
  section_path?: string | string[] | null;
  clause_no?: string | null;
  content?: string | null;
  score?: number | null;
  // Legacy history can lack the original PDF identity; it remains unverified.
  source_sha256?: string | null;
  page_number?: number | null;
  page_text_sha256?: string | null;
  provenance_version?: string | null;
  extractor_version?: string | null;
  [key: string]: unknown;
}

export interface AdditionalProduct {
  id?: number | string;
  plan_id?: string | null;
  product_id?: number | string;
  name?: string;
  product_name?: string;
  category?: string;
  image_url?: string | null;
  description?: string | null;
  min_premium?: number | string | null;
  annual_premium_budget?: number | string | null;
  target_group?: string | null;
  highlights?: string[];
  recommendation_reason?: string | null;
  reason?: string | null;
  status?: string | null;
  [key: string]: unknown;
}

export interface AdditionalPolicy {
  id?: string;
  policy_number?: string | null;
  application_no?: string | null;
  status?: string | null;
  effective_at?: string | null;
  expires_at?: string | null;
  holder_name?: string | null;
  insured_name?: string | null;
  insured_id_no_masked?: string | null;
  insured_phone?: string | null;
  coverage_amount?: number | string | null;
  premium_amount?: number | string | null;
  payment_frequency?: string | null;
  product_id?: number | string;
  product?: AdditionalProduct;
  coverage_snapshot?: Record<string, unknown> | null;
  policy_snapshot?: Record<string, unknown> | null;
  [key: string]: unknown;
}

export type WorkflowStageName =
  | 'research' | 'planning' | 'review' | 'revision'
  | 'awaiting_confirmation' | 'needs_info' | 'stopped';

export interface WorkflowStage {
  stage: WorkflowStageName;
  status: 'running' | 'completed' | 'blocked';
  message: string;
}

export type AdditionalInfo =
  | { type: 'clause_sources'; sources: ClauseSource[] }
  | { type: 'products'; title: string; products: AdditionalProduct[] }
  | { type: 'policies'; title: string; policies: AdditionalPolicy[] }
  | { type: 'handoff_ticket'; ticket: HandoffTicketRead }
  | { type: 'workflow_stages'; stages: WorkflowStage[] };
