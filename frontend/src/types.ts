/**
 * Types mirroring the backend's Pydantic schemas.
 *
 * Nullable fields are nullable here too. The backend never invents a value it
 * could not read from the export, so `orderValue: number | null` is the honest
 * shape and the UI has to render the null case.
 */

export type IssueCategory =
  | 'tracking_delay'
  | 'missing_delivery'
  | 'damaged_goods'
  | 'address_issue'
  | 'billing'
  | 'not_a_complaint'
  | 'unclassified'

export type RouteDecision =
  | 'auto_reply'
  | 'human_approval'
  | 'human_escalation'
  | 'no_action'

export type TicketStatus =
  | 'new'
  | 'processing'
  | 'auto_resolved'
  | 'needs_approval'
  | 'escalated'
  | 'closed_no_action'

export type StepStatus = 'pending' | 'running' | 'completed' | 'failed' | 'needs_approval'

export type DataIssue =
  | 'empty_body'
  | 'unparseable_timestamp'
  | 'missing_customer_name'
  | 'missing_email'
  | 'malformed_email'
  | 'no_order_reference'
  | 'no_order_value'
  | 'mixed_currencies'
  | 'non_english'
  | 'autoreply'
  | 'duplicate_submission'

export interface ComplaintTicket {
  id: string
  source_row: number
  channel: string
  customer_name: string | null
  customer_email: string | null
  subject: string | null
  text: string
  received_at: string | null
  order_ref: string | null
  order_value: number | null
  currency: string
  value_source: string
  language: string
  category: IssueCategory | null
  secondary_categories: IssueCategory[]
  classification_confidence: number
  severity: number
  severity_drivers: string[]
  status: TicketStatus
  route: RouteDecision | null
  route_reason: string | null
  data_issues: DataIssue[]
  duplicate_of: string | null
}

export interface ToolCall {
  tool_name: string
  tool_input: Record<string, unknown>
  tool_output: Record<string, unknown> | null
  status: StepStatus
  error: string | null
  started_at: string | null
  completed_at: string | null
}

export interface AgentThought {
  step_id: string
  thought: string
  tool_calls: ToolCall[]
  status: StepStatus
}

export interface ReplyDraft {
  ticket_id: string
  subject: string
  body: string
  tone: string
  language: string
  auto_send_eligible: boolean
  citations: string[]
  generated_by: string
}

export interface Classification {
  category: IssueCategory
  confidence: number
  secondary: IssueCategory[]
  severity: number
  severity_drivers: string[]
  matched_signals: string[]
  method: string
}

export interface ApprovalRequest {
  request_id: string
  thread_id: string
  ticket_id: string
  action_type: string
  action_details: Record<string, unknown>
  reason: string
  value: number | null
  currency: string
  draft: ReplyDraft | null
  created_at: string
  decided: boolean
  approved: boolean | null
  decided_at: string | null
  decided_by: string | null
  notes: string | null
}

/** Who wrote the draft, and which guardrail rejected the model's attempt. */
export interface DraftProvenance {
  generated_by?: 'llm' | 'template'
  reason?: string
  guardrail_violations?: string[]
  fallback?: boolean
  rejected_draft?: string
}

export interface AgentResponseData {
  thread_id: string
  ticket_id: string
  thoughts: AgentThought[]
  classification: Classification | null
  draft: ReplyDraft | null
  draft_provenance?: DraftProvenance
  route: RouteDecision | null
  route_reason: string | null
  requires_approval: boolean
  approval_request: ApprovalRequest | null
  evidence: Record<string, any>
  actions_taken: string[]
  next_actions: string[]
  final_response: string | null
}

export interface DataQualityReport {
  total_rows: number
  issue_counts: Record<string, number>
  pct_without_order_ref: number
  pct_without_value: number
  pct_unparseable_timestamp: number
  duplicate_submissions: number
  unique_issues_after_dedupe: number
  non_english: number
  empty_bodies: number
  autoreplies: number
  not_complaints: number
}

export interface TriageOverview {
  total_tickets: number
  category_breakdown: Record<string, number>
  status_breakdown: Record<string, number>
  route_breakdown: Record<string, number>
  auto_resolvable: number
  needs_approval: number
  escalated: number
  no_action: number
  mean_severity: number
  unclassified: number
  data_quality: DataQualityReport | null
}

export interface BatchTriageResult {
  total_tickets: number
  processed_tickets: number
  category_breakdown: Record<string, number>
  route_breakdown: Record<string, number>
  auto_resolved: number
  needs_approval: number
  escalated: number
  no_action: number
  automation_rate: number
  mean_severity: number
  mean_confidence: number
  exposure_by_category: Record<string, number>
  findings: string[]
  actions_taken: string[]
  human_required: string[]
  data_quality: DataQualityReport
  duration_seconds: number
}

export interface AgentConfig {
  max_auto_approval_value: number
  severity_escalation_threshold: number
  min_classification_confidence: number
  llm_enabled: boolean
  llm_model: string | null
  classifier_model?: string | null
  drafting_model?: string | null
  llm_drafting_enabled?: boolean
  llm_budget_usd?: number
  order_system_connected: boolean
}

/** /api/metrics — what the model actually did this run. */
export interface LlmMetrics {
  enabled: boolean
  classifier_model: string
  drafting_model: string
  drafting_enabled: boolean
  circuit: { state: 'closed' | 'open' | 'half_open'; consecutive_failures: number }
  provider_credit_exhausted: boolean
  models_out_of_credit: string[]
  fallback_models: string[]
  calls: number
  failed_calls: number
  cache_hits: number
  cache_hit_rate: number
  prompt_tokens: number
  completion_tokens: number
  total_cost_usd: number
  budget_usd: number
  budget_remaining_usd: number | null
  budget_exhausted: boolean
  latency_ms: { p50: number; p95: number }
  by_model: Record<string, { calls: number; cost_usd: number }>
  by_purpose: Record<string, number>
}

export interface MetricsResponse {
  llm: LlmMetrics
  tickets: { loaded: number; approvals_pending: number }
}

export interface IndexedDocument {
  document_id: string
  file_name: string | null
  file_type: string | null
  row_count: number | null
  column_count: number | null
  columns: string[]
  chunk_total: number | null
  uploaded_at: string | null
}

export interface DocumentMatch {
  content: string
  file_name: string | null
  document_id: string | null
  chunk_index: number | null
  distance: number | null
}

/** One event from the agent's SSE stream. */
export type StreamEvent =
  | { type: 'status'; status: string; message: string }
  | { type: 'thought'; data: AgentThought }
  | { type: 'thought_update'; data: AgentThought }
  | { type: 'tool_result'; data: { thought_id: string; tool: ToolCall } }
  | { type: 'route'; data: { route: RouteDecision; reason: string } }
  | { type: 'draft'; data: ReplyDraft }
  | { type: 'approval_required'; data: ApprovalRequest }
  | { type: 'final'; data: AgentResponseData }
  | { type: 'error'; message: string }
