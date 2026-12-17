"""Pydantic models shared by the ingestion, agent and API layers."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class IssueCategory(str, Enum):
    TRACKING_DELAY = "tracking_delay"
    MISSING_DELIVERY = "missing_delivery"
    DAMAGED_GOODS = "damaged_goods"
    ADDRESS_ISSUE = "address_issue"
    BILLING = "billing"
    NOT_A_COMPLAINT = "not_a_complaint"
    # Used when the agent's confidence is below threshold. It means "a human must
    # read this", not "miscellaneous".
    UNCLASSIFIED = "unclassified"


class DataIssue(str, Enum):
    """A specific, named defect found in one export row."""

    EMPTY_BODY = "empty_body"
    UNPARSEABLE_TIMESTAMP = "unparseable_timestamp"
    MISSING_CUSTOMER_NAME = "missing_customer_name"
    MISSING_EMAIL = "missing_email"
    MALFORMED_EMAIL = "malformed_email"
    NO_ORDER_REFERENCE = "no_order_reference"
    NO_ORDER_VALUE = "no_order_value"
    MIXED_CURRENCIES = "mixed_currencies"
    NON_ENGLISH = "non_english"
    AUTOREPLY = "autoreply"
    DUPLICATE_SUBMISSION = "duplicate_submission"
    # The message tries to steer the agent rather than describe a problem.
    POSSIBLE_PROMPT_INJECTION = "possible_prompt_injection"


class TicketStatus(str, Enum):
    NEW = "new"
    PROCESSING = "processing"
    AUTO_RESOLVED = "auto_resolved"
    NEEDS_APPROVAL = "needs_approval"
    ESCALATED = "escalated"
    CLOSED_NO_ACTION = "closed_no_action"


class RemedyType(str, Enum):
    """
    What money a reply commits, which is what the approval gate must act on.

    The order's value is not the same thing: a reply that only says "we are
    chasing the carrier" commits nothing, however expensive the order was.
    """

    NONE = "none"                # the reply commits no money at all
    CAPPED = "capped"            # commits at most a small fixed amount
    ORDER_VALUE = "order_value"  # commits a refund or replacement in full


class RouteDecision(str, Enum):
    """Where a ticket goes. Exactly one of these, decided by explicit rules."""

    AUTO_REPLY = "auto_reply"
    HUMAN_APPROVAL = "human_approval"
    HUMAN_ESCALATION = "human_escalation"
    NO_ACTION = "no_action"


class AgentStepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    NEEDS_APPROVAL = "needs_approval"


class ComplaintTicket(BaseModel):
    """One normalized complaint. Unknown values are None, never guessed."""

    id: str = Field(default_factory=lambda: str(uuid4()))
    # The provider's id for the message this came from; None for export rows.
    external_id: str | None = None
    source_row: int = 0
    channel: str = "unknown"

    customer_name: str | None = None
    customer_email: str | None = None
    subject: str | None = None
    text: str = ""
    raw_text: str = ""
    received_at: datetime | None = None

    order_ref: str | None = None
    order_value: float | None = None
    currency: str = "USD"
    value_source: str = "unknown"
    language: str = "en"

    category: IssueCategory | None = None
    secondary_categories: list[IssueCategory] = Field(default_factory=list)
    classification_confidence: float = 0.0
    severity: float = 0.0
    severity_drivers: list[str] = Field(default_factory=list)

    status: TicketStatus = TicketStatus.NEW
    route: RouteDecision | None = None
    route_reason: str | None = None

    data_issues: list[DataIssue] = Field(default_factory=list)
    dedupe_key: str = ""
    duplicate_of: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def is_actionable(self) -> bool:
        """False when there is nothing for the agent to act on."""
        return bool(self.text) and self.category != IssueCategory.NOT_A_COMPLAINT


class Classification(BaseModel):
    category: IssueCategory
    confidence: float
    secondary: list[IssueCategory] = Field(default_factory=list)
    severity: float
    severity_drivers: list[str] = Field(default_factory=list)
    matched_signals: list[str] = Field(default_factory=list)
    method: str = "rules"


class AgentToolCall(BaseModel):
    tool_name: str
    tool_input: dict[str, Any]
    tool_output: dict[str, Any] | None = None
    status: AgentStepStatus = AgentStepStatus.PENDING
    error: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @property
    def duration_ms(self) -> int | None:
        if self.started_at and self.completed_at:
            return int((self.completed_at - self.started_at).total_seconds() * 1000)
        return None


class AgentThought(BaseModel):
    step_id: str = Field(default_factory=lambda: str(uuid4()))
    thought: str
    tool_calls: list[AgentToolCall] = Field(default_factory=list)
    status: AgentStepStatus = AgentStepStatus.PENDING


class ReplyDraft(BaseModel):
    ticket_id: str
    subject: str
    body: str
    tone: str = "professional_empathetic"
    language: str = "en"
    # True only when policy permits sending without a human reading it first.
    auto_send_eligible: bool = False
    citations: list[str] = Field(default_factory=list)
    # "template" (deterministic) or "llm" (model-written, guardrails passed).
    generated_by: str = "template"


class AgentResponse(BaseModel):
    thread_id: str
    ticket_id: str
    thoughts: list[AgentThought] = Field(default_factory=list)
    classification: Classification | None = None
    draft: ReplyDraft | None = None
    # Who wrote the draft and why: "llm" when the model's text passed the
    # guardrails, "template" otherwise, with the rule that caught it. Surfaced
    # in the UI so a reviewer can see when the model was overruled.
    draft_provenance: dict[str, Any] = Field(default_factory=dict)
    route: RouteDecision | None = None
    route_reason: str | None = None
    requires_approval: bool = False
    approval_request: ApprovalRequest | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    actions_taken: list[str] = Field(default_factory=list)
    next_actions: list[str] = Field(default_factory=list)
    final_response: str | None = None
    completed_at: datetime | None = None


class ApprovalRequest(BaseModel):
    request_id: str = Field(default_factory=lambda: str(uuid4()))
    thread_id: str
    ticket_id: str
    action_type: str
    action_details: dict[str, Any] = Field(default_factory=dict)
    reason: str
    value: float | None = None
    currency: str = "USD"
    draft: ReplyDraft | None = None
    created_at: datetime = Field(default_factory=_utcnow)

    decided: bool = False
    approved: bool | None = None
    decided_at: datetime | None = None
    decided_by: str | None = None
    notes: str | None = None


class DataQualityReport(BaseModel):
    """What is wrong with the export itself. The first thing the client needs."""

    total_rows: int
    issue_counts: dict[str, int]
    pct_without_order_ref: float
    pct_without_value: float
    pct_unparseable_timestamp: float
    duplicate_submissions: int
    unique_issues_after_dedupe: int
    non_english: int
    empty_bodies: int
    autoreplies: int
    not_complaints: int


class TriageOverview(BaseModel):
    total_tickets: int
    category_breakdown: dict[str, int]
    status_breakdown: dict[str, int]
    route_breakdown: dict[str, int]
    auto_resolvable: int
    needs_approval: int
    escalated: int
    no_action: int
    mean_severity: float
    unclassified: int
    data_quality: DataQualityReport | None = None


class BatchTriageResult(BaseModel):
    total_tickets: int
    processed_tickets: int
    category_breakdown: dict[str, int]
    route_breakdown: dict[str, int]
    auto_resolved: int
    needs_approval: int
    escalated: int
    no_action: int
    automation_rate: float
    mean_severity: float
    mean_confidence: float
    exposure_by_category: dict[str, float]
    findings: list[str]
    actions_taken: list[str]
    human_required: list[str]
    data_quality: DataQualityReport
    duration_seconds: float


# Resolve the forward reference used in AgentResponse.
AgentResponse.model_rebuild()
