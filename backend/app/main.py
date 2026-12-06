from fastapi import FastAPI, HTTPException, Body
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from typing import List, Dict, Any, Optional
import uuid
import asyncio
from datetime import datetime

from .schemas import (
    ComplaintTicket, AgentResponse, BatchTriageResult,
    ApprovalRequest, TicketStatus
)
from .agent import LogisticsAgent
from .seed_data import generate_seed_tickets


app = FastAPI(title="Logistics AI Triage Agent", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

agent = LogisticsAgent()
ticket_store: Dict[str, ComplaintTicket] = {}
approval_store: Dict[str, ApprovalRequest] = {}


class ProcessTicketRequest(BaseModel):
    ticket: ComplaintTicket


class BatchTriageRequest(BaseModel):
    ticket_ids: Optional[List[str]] = None
    count: int = 2000


class ResumeAgentRequest(BaseModel):
    thread_id: str
    approval_id: str
    approved: bool
    notes: Optional[str] = None


@app.on_event("startup")
async def startup():
    tickets = generate_seed_tickets(2000)
    for t in tickets:
        ticket_store[t.id] = t


@app.get("/api/health")
async def health_check():
    return {"status": "healthy", "timestamp": datetime.utcnow().isoformat()}


@app.get("/api/tickets")
async def get_tickets(status: Optional[TicketStatus] = None, limit: int = 50):
    tickets = list(ticket_store.values())
    if status:
        tickets = [t for t in tickets if t.status == status]
    return {"tickets": tickets[:limit], "total": len(tickets)}


@app.get("/api/triage/overview")
async def get_triage_overview():
    total = len(ticket_store)
    category_counts = {}
    status_counts = {}
    for t in ticket_store.values():
        cat = t.category.value if t.category else "unknown"
        category_counts[cat] = category_counts.get(cat, 0) + 1
        status_counts[t.status.value] = status_counts.get(t.status.value, 0) + 1
    return {
        "total_tickets": total,
        "category_breakdown": category_counts,
        "status_breakdown": status_counts,
        "auto_resolvable": sum(1 for t in ticket_store.values() if t.order_value < 50 and t.severity_score < 0.8),
        "needs_approval": sum(1 for t in ticket_store.values() if t.order_value >= 50 or t.severity_score >= 0.8)
    }


@app.post("/api/agent/stream")
async def stream_agent_processing(request: ProcessTicketRequest):
    thread_id = str(uuid.uuid4())
    ticket_store[request.ticket.id] = request.ticket
    async def event_generator():
        async for chunk in agent.process_ticket_stream(request.ticket, thread_id):
            yield f"data: {chunk}"
    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.post("/api/triage/batch")
async def run_batch_triage(request: BatchTriageRequest):
    tickets = list(ticket_store.values())[:request.count]
    result = await agent.process_batch_triage(tickets)
    return result


@app.post("/api/agent/resume")
async def resume_agent_after_approval(request: ResumeAgentRequest):
    if request.approval_id not in approval_store:
        raise HTTPException(status_code=404, detail="Approval request not found")
    appr = approval_store[request.approval_id]
    appr.approved = request.approved
    appr.notes = request.notes
    return {
        "status": "resumed" if request.approved else "cancelled",
        "message": f"Agent processing {'resumed' if request.approved else 'cancelled'} based on approval decision"
    }


@app.get("/api/approvals/pending")
async def get_pending_approvals():
    return {"approvals": list(approval_store.values())}


@app.post("/api/tickets/{ticket_id}/reply")
async def send_customer_reply(ticket_id: str, reply_body: str = Body(...)):
    if ticket_id not in ticket_store:
        raise HTTPException(status_code=404, detail="Ticket not found")
    ticket_store[ticket_id].status = TicketStatus.RESOLVED
    return {"status": "sent", "ticket_id": ticket_id, "reply_sent": True}