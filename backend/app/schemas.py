from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any
from enum import Enum
from datetime import datetime
from uuid import uuid4


class IssueCategory(str, Enum):
    TRACKING_DELAY = "tracking_delay"
    MISSING_DELIVERY = "missing_delivery"
    DAMAGED_GOODS = "damaged_goods"
    ADDRESS_ISSUE = "address_issue"
    BILLING = "billing"
    OTHER = "other"


class TicketStatus(str, Enum):
    NEW = "new"
    PROCESSING = "processing"
    NEEDS_APPROVAL = "needs_approval"
    RESOLVED = "resolved"
    ESCALATED = "escalated"


class AgentStepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    NEEDS_APPROVAL = "needs_approval"


class ComplaintTicket(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    customer_email: str
    customer_name: str
    raw_text: str
    order_id: Optional[str] = None
    tracking_id: Optional[str] = None
    order_value: float = 0.0
    sentiment_score: float = 0.5
    severity_score: float = 0.5
    category: Optional[IssueCategory] = None
    status: TicketStatus = TicketStatus.NEW
    created_at: datetime = Field(default_factory=datetime.utcnow)
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AgentToolCall(BaseModel):
    tool_name: str
    tool_input: Dict[str, Any]
    tool_output: Optional[Dict[str, Any]] = None
    status: AgentStepStatus = AgentStepStatus.PENDING
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


class AgentThought(BaseModel):
    step_id: str = Field(default_factory=lambda: str(uuid4()))
    thought: str
    tool_calls: List[AgentToolCall] = Field(default_factory=list)
    status: AgentStepStatus = AgentStepStatus.PENDING
    needs_approval: bool = False
    approval_details: Optional[Dict[str, Any]] = None


class AgentResponse(BaseModel):
    thread_id: str
    thoughts: List[AgentThought] = Field(default_factory=list)
    final_response: Optional[str] = None
    actions_taken: List[str] = Field(default_factory=list)
    requires_approval: bool = False
    approval_request: Optional[Dict[str, Any]] = None
    next_actions: List[str] = Field(default_factory=list)


class BatchTriageResult(BaseModel):
    total_tickets: int
    processed_tickets: int
    category_breakdown: Dict[IssueCategory, int]
    auto_resolved: int
    needs_approval: int
    escalated: int
    resolution_rate: float
    average_severity: float
    findings_summary: str
    actions_taken: List[str]
    human_required: List[str]


class ApprovalRequest(BaseModel):
    request_id: str
    thread_id: str
    ticket_id: str
    action_type: str
    action_details: Dict[str, Any]
    reason: str
    required_value: float
    approved: bool = False
    notes: Optional[str] = None