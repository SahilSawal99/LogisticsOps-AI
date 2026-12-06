export type IssueCategory = 
  | 'tracking_delay' 
  | 'missing_delivery' 
  | 'damaged_goods' 
  | 'address_issue' 
  | 'billing' 
  | 'other'

export type TicketStatus = 
  | 'new' 
  | 'processing' 
  | 'needs_approval' 
  | 'resolved' 
  | 'escalated'

export type AgentStepStatus = 
  | 'pending' 
  | 'running' 
  | 'completed' 
  | 'failed' 
  | 'needs_approval'

export interface ComplaintTicket {
  id: string
  customer_email: string
  customer_name: string
  raw_text: string
  order_id?: string
  tracking_id?: string
  order_value: number
  sentiment_score: number
  severity_score: number
  category?: IssueCategory
  status: TicketStatus
  created_at: string
  metadata: Record<string, any>
}

export interface AgentToolCall {
  tool_name: string
  tool_input: Record<string, any>
  tool_output?: Record<string, any>
  status: AgentStepStatus
  started_at?: string
  completed_at?: string
}

export interface AgentThought {
  step_id: string
  thought: string
  tool_calls: AgentToolCall[]
  status: AgentStepStatus
  needs_approval: boolean
  approval_details?: Record<string, any>
}

export interface AgentResponseData {
  thread_id: string
  thoughts: AgentThought[]
  final_response?: string
  actions_taken: string[]
  requires_approval: boolean
  approval_request?: Record<string, any>
  next_actions: string[]
}

export interface BatchTriageResult {
  total_tickets: number
  processed_tickets: number
  category_breakdown: Record<IssueCategory, number>
  auto_resolved: number
  needs_approval: number
  escalated: number
  resolution_rate: number
  average_severity: number
  findings_summary: string
  actions_taken: string[]
  human_required: string[]
}

export interface TriageOverview {
  total_tickets: number
  category_breakdown: Record<string, number>
  status_breakdown: Record<string, number>
  auto_resolvable: number
  needs_approval: number
  escalated: number
}