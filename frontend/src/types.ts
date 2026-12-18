export type InsuranceCategory = 'medical' | 'critical_illness' | 'life' | 'accident';
export type LoginType = 'auto' | 'username' | 'email';

export type InsurancePlanStatus = 'uninsured' | 'applying' | 'insured';

export interface InsurancePlanItem {
  id: string;
  product_id: number;
  product_name: string;
  category: InsuranceCategory | string;
  image_url: string | null;
  priority: number;
  recommendation_reason: string | null;
  annual_premium_budget: string | number | null;
  status: InsurancePlanStatus | string;
  pending_order_id?: string | null;
}

export interface InsurancePlan {
  id: string;
  plan_name: string;
  summary: string | null;
  insured_profile: Record<string, unknown>;
  annual_premium_budget: string | number | null;
  status: InsurancePlanStatus | string;
  created_at: string;
  updated_at: string;
  items: InsurancePlanItem[];
}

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

export type UserRole = 'user' | 'agent' | 'admin';

export interface UserSummary {
  id: number;
  username: string;
  email: string;
  displayName: string | null;
  role?: UserRole | string;
}

export interface AuthSession {
  accessToken: string;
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

export type InterruptAction = 'approve' | 'reject' | 'discard';

export interface PlanInterrupt {
  interrupt_type?: 'plan_confirm';
  draft_id?: string | null;
  plan: unknown;
  change?: {
    operation: 'update' | 'delete';
    targets: Array<{ id: string; plan_name: string; updated_at: string }>;
    protected_count: number;
    original?: InsurancePlan | null;
  };
  confirm_info: string;
  action: InterruptAction[];
}

export interface HandoffTicketDraft {
  category: string;
  reason: string;
  contact_name: string;
  contact_phone: string;
  policy_no?: string | null;
  preferred_time?: string | null;
}

export interface HandoffInterrupt {
  interrupt_type: 'handoff_confirm';
  draft_id?: string | null;
  ticket: HandoffTicketDraft;
  confirm_info: string;
  action: InterruptAction[];
}

export interface ClaimDraft {
  incident_at?: string | null;
  policy_id: string;
  amount?: string | number | null;
  description: string;
  policy_number?: string | null;
  product_name?: string | null;
  insurer?: string | null;
  claim_type?: string | null;
}

export interface ClaimInterrupt {
  interrupt_type: 'claim_confirm';
  draft_id?: string | null;
  claim: ClaimDraft;
  confirm_info: string;
  action: InterruptAction[];
}

export type ChatInterrupt = PlanInterrupt | HandoffInterrupt | ClaimInterrupt;

export interface PendingInterrupt {
  threadId: string;
  interrupt: ChatInterrupt;
}

export interface HumanTicket {
  id: string;
  thread_id: string;
  category: string;
  reason: string;
  contact_name: string | null;
  contact_phone: string | null;
  policy_no: string | null;
  preferred_time: string | null;
  status: AgentTicketStatus | string;
  handler_note?: string | null;
  handled_at?: string | null;
  created_at: string;
  updated_at: string;
}

export type AgentTicketStatus =
  | 'open'
  | 'in_progress'
  | 'unreachable'
  | 'escalated'
  | 'resolved'
  | 'closed';

export interface AgentTicket {
  id: string;
  thread_id: string;
  user_id: number;
  category: string;
  reason: string;
  contact_name: string | null;
  contact_phone: string | null;
  policy_no: string | null;
  preferred_time: string | null;
  status: AgentTicketStatus | string;
  handler_note: string | null;
  handled_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface AgentTicketUpdatePayload {
  expected_updated_at: string;
  status: AgentTicketStatus;
  handler_note?: string | null;
}

export interface ClauseSource {
  source_id: string;
  clause_name?: string | null;
  document_name?: string | null;
  section_path?: string | string[] | null;
  clause_no?: string | null;
  content?: string | null;
  score?: number | null;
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

export type AdditionalInfo =
  | { type: 'clause_sources'; sources: ClauseSource[] }
  | { type: 'products'; title: string; products: AdditionalProduct[] }
  | { type: 'policies'; title: string; policies: AdditionalPolicy[] };

export type PolicyStatus = 'pending' | 'active' | 'expired' | 'terminated';

export interface PolicyRecord {
  id: string;
  product_id: number;
  product_name: string;
  category: InsuranceCategory | string;
  insurer: string;
  image_url: string | null;
  clause_name: string | null;
  policy_number: string;
  application_no: string | null;
  status: PolicyStatus | string;
  effective_at: string;
  expires_at: string | null;
  holder_name: string | null;
  insured_name: string | null;
  insured_id_no_masked: string | null;
  insured_phone: string | null;
  coverage_amount: string | number | null;
  premium_amount: string | number | null;
  payment_frequency: string | null;
  beneficiary: Record<string, unknown> | null;
  policy_snapshot: Record<string, unknown> | null;
  coverage_snapshot: Record<string, unknown> | null;
  paid_at: string | null;
  issued_at: string | null;
  created_at: string;
  updated_at: string;
}

export type OrderStatus =
  | 'pending_payment'
  | 'pending_policy'
  | 'paid'
  | 'completed'
  | 'cancelled';

export interface OrderItemSnapshot {
  plan_id?: string;
  plan_item_id?: string;
  product_id?: number;
  product_name?: string;
  category?: string;
  insurer?: string;
  premium_amount?: number | string | null;
  [key: string]: unknown;
}

export interface OrderRecord {
  id: string;
  thread_id: string | null;
  order_number: string;
  confirmation_id: string | null;
  items: OrderItemSnapshot[];
  quote_ids: string[];
  total_premium: string | number;
  recommendation_snapshot: Record<string, unknown> | null;
  status: OrderStatus | string;
  created_at: string;
  updated_at: string;
}

export type ClaimStatus = 'submitted' | 'reviewing' | 'approved' | 'rejected' | 'paid';

export interface ClaimRecord {
  requested_amount: string | number | null;
  approved_amount: string | number | null;
  incident_at?: string | null;
  id: string;
  policy_id: string | null;
  policy_number: string | null;
  product_id: number | null;
  product_name: string | null;
  insurer: string | null;
  claim_number: string | null;
  claim_type: InsuranceCategory | string;
  amount: string | number | null;
  description: string | null;
  status: ClaimStatus | string;
  review_note?: string | null;
  submitted_at: string;
  reviewed_at?: string | null;
  updated_at: string;
}

export interface ClaimCreatePayload {
  incident_at?: string | null;
  policy_id: string;
  amount?: number | null;
  description: string;
}

export interface AgentClaim {
  requested_amount: string | number | null;
  approved_amount: string | number | null;
  incident_at?: string | null;
  id: string;
  user_id: number;
  username: string | null;
  display_name: string | null;
  policy_id: string | null;
  policy_number: string | null;
  product_id: number | null;
  product_name: string | null;
  insurer: string | null;
  claim_number: string | null;
  claim_type: InsuranceCategory | string;
  amount: string | number | null;
  description: string | null;
  status: ClaimStatus | string;
  review_note: string | null;
  submitted_at: string;
  reviewed_at: string | null;
  updated_at: string;
}

export interface AgentClaimUpdatePayload {
  status: ClaimStatus;
  expected_updated_at: string;
  approved_amount?: number | null;
  review_note?: string | null;
}

export interface PaginationParams {
  page: number;
  page_size: number;
}

export interface PageResult<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
}

export type PricingMode =
  | 'table'
  | 'mock_adapter'
  | 'demo_formula'
  | 'insurer_api'
  | 'local_fallback';

export type PricingSchemaSource = 'configured' | 'category_default';

export type PricingFieldType = 'plan_select' | 'integer' | 'select' | 'money';

export interface PricingFieldOption {
  value: string | number;
  label: string;
  description?: string | null;
}

export interface PricingField {
  key: string;
  label: string;
  type: PricingFieldType;
  required: boolean;
  min?: number | null;
  max?: number | null;
  options?: unknown[] | null;
  options_ref?: string | null;
  default?: unknown;
}

export interface PricingSchema {
  health_disclosure_required?: boolean;
  guardian_required?: boolean;
  product_id: number;
  product_name: string;
  category: InsuranceCategory | string;
  insurer: string;
  scenario: string;
  schema_id: string | null;
  schema_version: string;
  source: PricingSchemaSource;
  title: string;
  fields: PricingField[];
  plan_options: PricingFieldOption[];
  rules: Array<Record<string, unknown>>;
  default_answers: Record<string, unknown>;
}

export interface QuoteBreakdownItem {
  label: string;
  value: string;
  factor?: number | null;
  amount?: string | number | null;
}

export interface PremiumQuote {
  health_disclosure_required?: boolean;
  guardian_required?: boolean;
  id: string;
  product_id: number;
  product_name: string;
  category: InsuranceCategory | string;
  insurer: string;
  pricing_mode: PricingMode | string;
  schema_version: string | null;
  total_premium: string | number;
  currency: string;
  answers: Record<string, unknown>;
  breakdown: QuoteBreakdownItem[];
  mode_description: string;
  notes: string[];
  expires_at: string;
  created_at: string;
  expired: boolean;
}

export type InsuredRelation = 'self' | 'spouse' | 'child' | 'parent';
export type BeneficiaryType = 'legal' | 'designated';

export interface HealthDisclosurePayload {
  has_abnormal: boolean;
  abnormal_items: string[];
  note?: string | null;
}

export interface ApplicantPartyPayload {
  name: string;
  id_no: string;
  phone: string;
}

export interface InsuredPartyPayload extends ApplicantPartyPayload {
  relation_to_holder: InsuredRelation;
  birth_date?: string | null;
  gender?: 'male' | 'female';
}

export interface BeneficiaryPayload {
  type: BeneficiaryType;
  name?: string | null;
  relation?: string | null;
  ratio?: number | null;
}

export interface OrderCreatePayload {
  quote_id: string;
  plan_id?: string | null;
  plan_item_id?: string | null;
  client_request_id?: string | null;
  disclosures_accepted: boolean;
  health_disclosure?: HealthDisclosurePayload;
  holder: ApplicantPartyPayload;
  insured: InsuredPartyPayload;
  beneficiary: BeneficiaryPayload;
}

export interface OrderPaymentResult {
  order: OrderRecord;
  policy: PolicyRecord;
}

export interface ProfileAssetsSummary {
  policies_total: number;
  active_policies_count: number;
  orders_total: number;
  plans_total: number;
  claims_total: number;
  tickets_total: number;
  open_tickets_count: number;
}

export interface AgentAuditLogRecord {
  id: string;
  entity_type: string;
  entity_id: string;
  action: string;
  operator_type: string;
  operator_id: number | null;
  operator_name: string | null;
  before_state: Record<string, unknown> | null;
  after_state: Record<string, unknown> | null;
  note: string | null;
  created_at: string;
}
