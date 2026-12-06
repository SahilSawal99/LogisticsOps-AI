from typing import AsyncGenerator, Dict, Any, List
from datetime import datetime
import asyncio
import json
from .schemas import (
    ComplaintTicket, AgentThought, AgentToolCall, AgentResponse,
    AgentStepStatus, TicketStatus, BatchTriageResult, IssueCategory
)
from .tools import OrderTools, TicketClassifier


class LogisticsAgent:
    def __init__(self):
        self.tools = OrderTools()
        self.classifier = TicketClassifier()

    async def process_ticket_stream(
        self,
        ticket: ComplaintTicket,
        thread_id: str
    ) -> AsyncGenerator[str, None]:
        response = AgentResponse(thread_id=thread_id)

        yield json.dumps({
            "type": "status",
            "status": "analyzing",
            "message": "Analyzing complaint ticket..."
        }) + "\n\n"
        await asyncio.sleep(0.4)

        thought1 = AgentThought(
            thought="First I need to classify this ticket and extract key metadata from the customer message."
        )
        thought1.status = AgentStepStatus.RUNNING
        yield json.dumps({"type": "thought", "data": thought1.model_dump()}) + "\n\n"
        await asyncio.sleep(0.3)

        category, sentiment, severity = self.classifier.classify(ticket.raw_text)
        order_info = self.classifier.extract_order_info(ticket.raw_text)
        ticket.category = category
        ticket.sentiment_score = sentiment
        ticket.severity_score = severity
        ticket.order_id = ticket.order_id or order_info["order_id"]
        ticket.tracking_id = ticket.tracking_id or order_info["tracking_id"]
        ticket.order_value = ticket.order_value or order_info["order_value"]

        thought1.status = AgentStepStatus.COMPLETED
        yield json.dumps({"type": "thought_update", "data": thought1.model_dump()}) + "\n\n"

        thought2 = AgentThought(
            thought=f"Ticket classified as {category.value}. Now I need to look up the order status to verify delivery details."
        )
        thought2.status = AgentStepStatus.RUNNING
        yield json.dumps({"type": "thought", "data": thought2.model_dump()}) + "\n\n"

        tool1 = AgentToolCall(
            tool_name="get_order_status",
            tool_input={"order_id": ticket.order_id or "UNKNOWN"}
        )
        tool1.status = AgentStepStatus.RUNNING
        tool1.started_at = datetime.utcnow()
        thought2.tool_calls.append(tool1)
        yield json.dumps({"type": "tool_call", "data": {"thought_id": thought2.step_id, "tool": tool1.model_dump()}}) + "\n\n"

        order_status = await self.tools.get_order_status(ticket.order_id or "UNKNOWN")
        tool1.tool_output = order_status
        tool1.status = AgentStepStatus.COMPLETED
        tool1.completed_at = datetime.utcnow()
        yield json.dumps({"type": "tool_output", "data": {"thought_id": thought2.step_id, "tool": tool1.model_dump()}}) + "\n\n"
        await asyncio.sleep(0.2)

        tool2 = AgentToolCall(
            tool_name="search_policy_docs",
            tool_input={"query": category.value, "category": category.value}
        )
        tool2.status = AgentStepStatus.RUNNING
        tool2.started_at = datetime.utcnow()
        yield json.dumps({"type": "tool_call", "data": {"thought_id": thought2.step_id, "tool": tool2.model_dump()}}) + "\n\n"

        policy_results = await self.tools.search_policy_docs(category.value, category.value)
        tool2.tool_output = policy_results
        tool2.status = AgentStepStatus.COMPLETED
        tool2.completed_at = datetime.utcnow()
        yield json.dumps({"type": "tool_output", "data": {"thought_id": thought2.step_id, "tool": tool2.model_dump()}}) + "\n\n"

        thought2.status = AgentStepStatus.COMPLETED
        yield json.dumps({"type": "thought_update", "data": thought2.model_dump()}) + "\n\n"

        thought3 = AgentThought(
            thought=f"Order value is ${ticket.order_value}. Severity is {severity:.2f}. Checking if human approval is required."
        )
        thought3.status = AgentStepStatus.RUNNING
        yield json.dumps({"type": "thought", "data": thought3.model_dump()}) + "\n\n"
        await asyncio.sleep(0.3)

        approval_check = await self.tools.request_human_approval(
            action_type="refund_or_resolution",
            details={"value": ticket.order_value, "severity": severity},
            threshold=50.0
        )

        if approval_check["requires_approval"]:
            thought3.needs_approval = True
            thought3.approval_details = approval_check
            response.requires_approval = True
            response.approval_request = {
                "ticket_id": ticket.id,
                "action": "resolution",
                "value": ticket.order_value,
                "reason": approval_check["approval_reason"]
            }
            yield json.dumps({"type": "approval_required", "data": response.approval_request}) + "\n\n"

        tool3 = AgentToolCall(
            tool_name="draft_customer_reply",
            tool_input={
                "ticket_id": ticket.id,
                "category": category.value,
                "context": {
                    "name": ticket.customer_name,
                    "order_id": ticket.order_id,
                    "eta": order_status.get("estimated_delivery", "N/A"),
                    "amount": ticket.order_value
                }
            }
        )
        tool3.status = AgentStepStatus.RUNNING
        tool3.started_at = datetime.utcnow()
        thought3.tool_calls.append(tool3)
        yield json.dumps({"type": "tool_call", "data": {"thought_id": thought3.step_id, "tool": tool3.model_dump()}}) + "\n\n"

        draft = await self.tools.draft_customer_reply(
            ticket.id, category.value,
            {"name": ticket.customer_name, "order_id": ticket.order_id, "eta": "3 days", "amount": ticket.order_value}
        )
        tool3.tool_output = draft
        tool3.status = AgentStepStatus.COMPLETED
        tool3.completed_at = datetime.utcnow()
        yield json.dumps({"type": "tool_output", "data": {"thought_id": thought3.step_id, "tool": tool3.model_dump()}}) + "\n\n"

        thought3.status = AgentStepStatus.COMPLETED
        yield json.dumps({"type": "thought_update", "data": thought3.model_dump()}) + "\n\n"

        response.thoughts = [thought1, thought2, thought3]
        response.actions_taken = [
            f"Classified ticket as {category.value}",
            f"Retrieved order status from {order_status.get('carrier', 'carrier')}",
            "Searched policy documentation for resolution guidelines",
            "Generated customer reply draft"
        ]
        response.next_actions = [
            "Review and send draft reply",
            f"Monitor order status for next {order_status.get('estimated_delivery', 'delivery window')}",
            "Follow up with customer if no resolution within 24 hours"
        ]
        response.final_response = f"Processed ticket #{ticket.order_id} - classified as {category.value}, order status: {order_status.get('status', 'unknown')}. Reply draft generated and ready for review."

        yield json.dumps({"type": "final", "data": response.model_dump()}) + "\n\n"

    async def process_batch_triage(
        self,
        tickets: List[ComplaintTicket]
    ) -> BatchTriageResult:
        category_counts = {cat: 0 for cat in IssueCategory}
        auto_resolved = 0
        needs_approval = 0
        escalated = 0
        total_severity = 0.0

        for ticket in tickets:
            category, sentiment, severity = self.classifier.classify(ticket.raw_text)
            order_info = self.classifier.extract_order_info(ticket.raw_text)
            ticket.category = category
            ticket.sentiment_score = sentiment
            ticket.severity_score = severity
            ticket.order_value = order_info["order_value"] or ticket.order_value
            category_counts[category] += 1
            total_severity += severity

            if ticket.order_value > 50.0 or severity > 0.8:
                needs_approval += 1
                ticket.status = TicketStatus.NEEDS_APPROVAL
            elif severity > 0.9:
                escalated += 1
                ticket.status = TicketStatus.ESCALATED
            else:
                auto_resolved += 1
                ticket.status = TicketStatus.RESOLVED

        return BatchTriageResult(
            total_tickets=len(tickets),
            processed_tickets=len(tickets),
            category_breakdown=category_counts,
            auto_resolved=auto_resolved,
            needs_approval=needs_approval,
            escalated=escalated,
            resolution_rate=auto_resolved / len(tickets) if tickets else 0,
            average_severity=total_severity / len(tickets) if tickets else 0,
            findings_summary=f"Processed {len(tickets)} tickets. {auto_resolved} auto-resolved ({auto_resolved/len(tickets)*100:.1f}%), {needs_approval} require approval, {escalated} escalated to human agents.",
            actions_taken=[
                f"Classified all {len(tickets)} tickets into root-cause categories",
                f"Auto-resolved {auto_resolved} tickets within policy thresholds",
                f"Flagged {needs_approval} tickets for value > $50 review"
            ],
            human_required=[f"{cat.value}: {count} tickets" for cat, count in category_counts.items() if count > 0]
        )