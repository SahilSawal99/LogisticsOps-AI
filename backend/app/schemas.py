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


# --------------------------------------------------------------------------- #
# Chat: the customer-facing contract (LOG-001 Phase 1)
# --------------------------------------------------------------------------- #


class ChatDecision(str, Enum):
    """
    What happened to this query. The one field a caller must read.

    Separate from `RouteDecision`, which says who handles a *ticket*. This
    says what the agent did with a *question*, and the two are not the same:
    a question can be answered while its ticket still waits for a human.
    """

    ANSWERED = "answered"
    ESCALATED = "escalated"
    NEEDS_MORE_INFO = "needs_more_info"
    # The agent could not reach something it needed. Not an error the
    # customer caused, and never dressed up as an answer.
    UNAVAILABLE = "unavailable"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class ActionStatus(str, Enum):
    """
    What was actually done. Never claims more than the backend confirmed.

    `RECORDED_NOT_SENT` exists because no mail provider is configured: a
    reply is stored against the ticket and nothing leaves the building. Saying
    "sent" would be the exact failure this ticket is written to prevent.
    """

    NONE = "none"
    RECORDED_NOT_SENT = "recorded_not_sent"
    APPROVAL_REQUIRED = "approval_required"
    ESCALATED = "escalated"
    FAILED = "failed"


class Source(BaseModel):
    """
    One fact's provenance, carried to the customer-facing answer.

    `retrieved_at` is when *this* fact was read, not when the response was
    assembled: a policy clause loaded at startup and an order looked up a
    moment ago have different ages, and collapsing them would hide that.
    """

    kind: str                      # "order_lookup" | "policy" | "ticket"
    id: str | None = None
    detail: str | None = None
    retrieved_at: datetime
    # "stub", "placeholder_policy_set", or a real provider's name. Carried so
    # nothing can present demo data as live.
    source: str = "unknown"


class Escalation(BaseModel):
    """Present only when a case really exists in the database."""

    case_reference: str
    reason: str
    status: str = "open"
    created_at: datetime


class ChatRequest(BaseModel):
    """
    What the browser may send. Deliberately small.

    There is no field for a system prompt, a role, a model or a temperature.
    Those live on the server, and anything resembling one in `message` is
    treated as complaint text, which is what it is.
    """

    message: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = Field(default=None, max_length=64)
    # Offered by the customer, never trusted as proof of identity on its own.
    order_ref: str | None = Field(default=None, max_length=64)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=40)


class AnswerSource(str, Enum):
    """
    What actually wrote the reply the customer is reading.

    LOG-002 requires this distinction to be visible in both the response and
    the record, and the reason is concrete: on the day this was added the
    OpenRouter account was out of credit, so every live reply came from the
    deterministic template — and nothing in the API said so. The replies were
    correct and complete, which is exactly what makes the omission dangerous:
    an operator reviewing them, or a report counting them, had no way to tell
    a model-written answer from a fallback.

    A deterministic fallback must never be able to pass as a live model reply.
    """

    #: An LLM wrote it and the evidence validator passed it.
    LIVE_MODEL = "live_model"
    #: A deterministic template wrote it -- no model was used, or the model's
    #: draft was rejected. `answer_source_reason` says which.
    DETERMINISTIC = "deterministic"
    #: No answer was attempted because a provider the answer depended on could
    #: not be reached.
    INTEGRATION_UNAVAILABLE = "integration_unavailable"
    #: The reply exists to hand the conversation to a person.
    HUMAN_ESCALATION = "human_escalation"


class ChatResponse(BaseModel):
    """The shape LOG-001 specifies, and the only shape /api/chat returns."""

    conversation_id: str
    answer: str
    decision: ChatDecision
    risk_level: RiskLevel
    sources: list[Source] = Field(default_factory=list)
    retrieved_at: datetime
    escalation: Escalation | None = None
    needs_more_information: list[str] = Field(default_factory=list)
    action_status: ActionStatus = ActionStatus.NONE

    # What wrote this answer, and why. Never omitted: a caller that cannot
    # tell a model reply from a template is the problem this field exists for.
    answer_source: AnswerSource = AnswerSource.DETERMINISTIC
    answer_source_reason: str | None = None
    #: The model that wrote it, when one did. `None` on every other path, so
    #: a populated value is itself evidence that a model was called.
    model: str | None = None

    # Not in the ticket's list, and useful enough to keep: which ticket this
    # turn produced, so an operator can find it from a customer's reference.
    ticket_id: str | None = None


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
