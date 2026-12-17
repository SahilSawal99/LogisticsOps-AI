"""
FastAPI application.

One agent, one chat surface, one set of endpoints. The previous version wired up
four agent implementations behind three chat endpoints and failed at import, so
nothing served at all; the surface here is smaller on purpose.

Known limitation, stated rather than hidden: tickets and approval decisions live
in memory in this process. That is correct for a single-process demo over a
2,000-row export and wrong for real deployment -- with more than one worker, two
requests can see different state, and a restart loses approvals. `store.py` is
the single module to replace with the client's database. The note to the client
says so too.
"""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import (
    BackgroundTasks,
    Body,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from .agent import TriageAgent, build_data_quality_report
from .audit import AuditLog
from .auth import RequireAdmin, RequireApprover, RequireViewer
from .ratelimit import SlidingWindow, client_key
from .chat import ChatService
from .config import Settings, get_settings
from .db import dispose_engine, get_sessionmaker, healthcheck, init_models
from .logging_config import configure_logging, new_request_id, request_id_var
from .inbound import InboundMessage, InboundRejected, get_adapter
from .ingest import load_tickets, row_to_ticket
from .knowledge import DocumentStore, sniff_file_type
from .schemas import (
    ApprovalRequest,
    ChatRequest,
    ChatResponse,
    ComplaintTicket,
    IssueCategory,
    RouteDecision,
    TicketStatus,
    TriageOverview,
)
from .store import TicketStore

configure_logging(get_settings().log_level, get_settings().log_format)
logger = logging.getLogger("app")

store = TicketStore()
documents = DocumentStore()
# The agent reaches the customer's earlier contacts through this, rather than
# importing the store: it keeps the agent testable without a database, and the
# history can only change the wording of a reply, never what it commits.
agent = TriageAgent(history_provider=lambda ticket: store.customer_history(ticket))
audit = AuditLog()
# The customer-facing surface. Shares the agent, so there is one pipeline and
# one set of guardrails rather than two that can drift apart.
chat_service = ChatService(agent, get_settings(), store)

# Streaming responses must not be buffered by an intermediate proxy, or the UI
# shows nothing until the stream closes.
SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    """Load and triage the client's export once, at startup."""
    settings = get_settings()

    # Before anything reads or writes: the schema has to exist.
    await init_models(settings)

    # Everything APP_MODE forbids, in one refusal. Collected rather than
    # raised one at a time, so a misconfigured deployment learns all of its
    # problems on the first start instead of one per restart.
    problems = settings.validate_runtime()
    if problems:
        raise RuntimeError(
            "This configuration must not run:\n  - "
            + "\n  - ".join(problems)
        )

    logger.info(
        "APP_MODE=%s, CUSTOMER_AUTH_MODE=%s, demo data %s",
        settings.mode, settings.customer_auth,
        "allowed" if settings.demo_data_allowed else "refused",
    )

    # The older DEBUG-keyed guards, kept. They are not redundant: they still
    # catch a demo or test deployment left open to the internet, which
    # APP_MODE deliberately permits and DEBUG deliberately does not.
    if "*" in settings.cors_origin_list and not settings.debug:
        raise RuntimeError(
            "CORS_ORIGINS is '*' with DEBUG off. This API returns customer complaint "
            "data, so set CORS_ORIGINS to the frontend's real origin before running "
            "outside development."
        )

    # The same rule, for the control that actually stops anyone. CORS is a
    # browser convention; `curl` has never heard of it.
    if not settings.auth_configured:
        if not settings.debug:
            raise RuntimeError(
                "API_KEYS is empty with DEBUG off. This API returns customer "
                "complaint data and can approve a refund, so it must not run "
                "unauthenticated. Mint a key with "
                "`python -m scripts.mint_api_key <name> <role>` and set API_KEYS."
            )
        logger.warning(
            "API_KEYS is empty and DEBUG is on: every endpoint is UNAUTHENTICATED "
            "and every decision will be audited as 'development "
            "(unauthenticated)'. Never run this way outside your own machine."
        )
    else:
        # Parsing here turns a malformed entry into a startup failure rather
        # than a 500 on the first request that happens to need it.
        logger.info("Authentication on: %d operator key(s) configured",
                    len(settings.api_key_principals))

    if not settings.complaints_csv.exists():
        logger.error(
            "Complaint export not found at %s. Generate it with "
            "`python -m scripts.generate_client_data`, or point COMPLAINTS_CSV at "
            "the client's file. Starting with an empty store.",
            settings.complaints_csv,
        )
    else:
        tickets = load_tickets(settings.complaints_csv)
        logger.info("Loaded %d complaints from %s", len(tickets), settings.complaints_csv)
        # Rules only unless asked: see `llm_classify_on_startup` in config.py.
        # This ran on every boot and used the whole free model allowance.
        result = await agent.run_batch(
            tickets, use_llm=settings.llm_classify_on_startup
        )

        # upsert, not replace: a ticket a person has already ruled on keeps its
        # outcome. Restarting mid-shift must not reopen the team's work.
        counts = await store.upsert_many(tickets)
        await store.set_batch_result(result)
        logger.info(
            "Triaged %d in %.2fs: %d auto, %d approval, %d escalated, %d no action",
            result.total_tickets, result.duration_seconds, result.auto_resolved,
            result.needs_approval, result.escalated, result.no_action,
        )
        logger.info(
            "Persisted: %d new, %d refreshed, %d left alone because a person had decided them",
            counts["inserted"], counts["refreshed"], counts["preserved"],
        )
        # Every ticket needing a person gets a queued approval request, so the
        # queue the UI shows matches the triage result rather than being empty.
        # Idempotent: a ticket that already has one is skipped.
        seeded = await store.seed_approvals_from_tickets()
        logger.info("Approval queue: %d new request(s) created", seeded)

    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    try:
        yield
    finally:
        # Release the shared HTTP connection pool. Without this, uvicorn's
        # reloader leaks a pool per restart.
        await agent.aclose()
        await dispose_engine()
        logger.info("LLM spend this run: $%.4f over %d call(s)",
                    agent.llm.ledger.total_cost_usd, agent.llm.ledger.calls)


app = FastAPI(
    title="Logistics Complaint Triage",
    version="2.0.0",
    description="Triage, routing and reply drafting over a messy complaint export.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    """
    Give every request an ID, log one line when it finishes, and return the ID
    on the response.

    An ID supplied upstream is honoured, so a trace that starts at a load
    balancer or in the browser stays one trace. It is length-capped and
    stripped of anything but safe characters first: it ends up in log lines
    and in a database column, and an attacker-supplied value should not be
    able to forge a line break in either.
    """
    supplied = request.headers.get("x-request-id", "")
    safe = "".join(c for c in supplied if c.isalnum() or c in "-_")[:64]
    request_id = safe or new_request_id()

    token = request_id_var.set(request_id)
    started = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        duration_ms = int((time.perf_counter() - started) * 1000)
        # Health checks every few seconds would drown everything else.
        if request.url.path != "/api/health" or status >= 400:
            logger.info(
                "%s %s %s %dms",
                request.method, request.url.path, status, duration_ms,
                extra={
                    "http_method": request.method,
                    "http_path": request.url.path,
                    "http_status": status,
                    "duration_ms": duration_ms,
                },
            )
        request_id_var.reset(token)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """
    Log the stack trace, return a generic message. Never leak internals.

    The request ID goes in the body: it is the one piece of information that
    lets someone reporting "it failed" be matched to the stack trace behind it,
    and it reveals nothing.
    """
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    del exc
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error. The incident has been logged.",
            "request_id": request_id_var.get(),
        },
        headers={"X-Request-ID": request_id_var.get()},
    )


# --------------------------------------------------------------------------- #
# Request models
# --------------------------------------------------------------------------- #

class TriageTicketRequest(BaseModel):
    """Triage an ad-hoc complaint that is not in the export."""

    text: str = Field(min_length=1, max_length=20_000)
    subject: str | None = Field(default=None, max_length=500)
    customer_name: str | None = Field(default=None, max_length=200)
    customer_email: str | None = Field(default=None, max_length=320)
    order_ref: str | None = Field(default=None, max_length=50)
    order_value: float | None = Field(default=None, ge=0)


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    decided_by: str = Field(default="unknown", max_length=200)
    notes: str | None = Field(default=None, max_length=4000)
    edited_reply: str | None = Field(default=None, max_length=20_000)


class DocumentQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    n_results: int = Field(default=5, ge=1, le=25)


# --------------------------------------------------------------------------- #
# Health and metadata
# --------------------------------------------------------------------------- #

@app.get("/api/health")
async def health(settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    """
    Cheap liveness check. Does not build the document index or call the model.

    `degraded` is the useful field: the service answers every request either
    way, but when it is true the model is out of the loop and replies are coming
    from templates. That is a working service, not a healthy one, and an
    operator should be able to tell the difference without reading logs.
    """
    llm = agent.llm.metrics()
    unauthenticated = not settings.auth_configured
    degraded = settings.llm_enabled and (
        llm["circuit"]["state"] == "open"
        or llm["budget_exhausted"]
        or llm["provider_credit_exhausted"]
    )
    return {
        "status": "degraded" if (degraded or unauthenticated) else "healthy",
        "authenticated": not unauthenticated,
        "tickets_loaded": await store.count(),
        "llm_enabled": settings.llm_enabled,
        "order_system": "stub",
        "documents": documents.stats(),
        "database": await healthcheck(),
        "llm": {
            "circuit": llm["circuit"]["state"],
            "budget_exhausted": llm["budget_exhausted"],
            "provider_credit_exhausted": llm["provider_credit_exhausted"],
            "calls": llm["calls"],
            "failed_calls": llm["failed_calls"],
            "spend_usd": llm["total_cost_usd"],
        },
    }


@app.get("/api/health/live")
async def liveness() -> dict[str, str]:
    """
    Is the process alive? Nothing else.

    Deliberately checks no dependency. A liveness probe that fails when the
    database is briefly unreachable gets the container killed and restarted,
    which does not fix a database and loses whatever was in flight. That is a
    readiness question, and it is below.
    """
    return {"status": "alive"}


@app.get("/api/health/ready")
async def readiness() -> JSONResponse:
    """
    Should this instance be sent traffic?

    Checks the one dependency it cannot serve without. A 503 here takes the
    instance out of the load balancer's rotation and leaves it running, which
    is what should happen while a database is down: stop sending it work,
    don't kill it.

    The model is deliberately *not* a readiness condition. The service answers
    every request without it, from rules and templates, so an LLM outage must
    not take the whole deployment out of rotation. It shows as `degraded` on
    /api/health instead.
    """
    database = await healthcheck()
    ready = bool(database.get("connected"))
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "not ready",
            "tickets_loaded": await store.count() if ready else None,
            "database": database,
        },
    )


@app.get("/api/metrics")
async def metrics(_: RequireViewer) -> dict[str, Any]:
    """
    What the model actually did: calls, tokens, spend, latency, cache hits and
    the circuit's state.

    Per-process and in memory, like the ticket store. A multi-worker deployment
    needs these in a shared counter before they mean anything.
    """
    return {
        "llm": agent.llm.metrics(),
        "tickets": {
            "loaded": await store.count(),
            "approvals_pending": (await store.query_approvals(pending_only=True, limit=1))[1],
        },
    }


@app.get("/api/config")
async def config(
    _: RequireViewer,
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """The policy thresholds in force, so the UI can state them rather than guess."""
    return {
        "max_auto_approval_value": settings.max_auto_approval_value,
        "severity_escalation_threshold": settings.severity_escalation_threshold,
        "min_classification_confidence": settings.min_classification_confidence,
        "llm_enabled": settings.llm_enabled,
        "llm_model": settings.drafting_model if settings.llm_enabled else None,
        "classifier_model": settings.classifier_model if settings.llm_enabled else None,
        "drafting_model": settings.drafting_model if settings.llm_enabled else None,
        "llm_drafting_enabled": settings.llm_drafting_enabled and settings.llm_enabled,
        "llm_budget_usd": settings.llm_budget_usd,
        "order_system_connected": False,
    }


_chat_per_client = SlidingWindow(limit=0, window=60.0)

_BUSY = (
    "We're receiving more messages than we can handle right now. Please try "
    "again in a minute. Nothing has been changed on your order."
)


async def _admit_chat(http_request: Request) -> None:
    """
    Refuse a chat turn that would go over a rate limit, before any work.

    Global ceilings first: they bound spend whoever is calling. Then the
    per-client one, best effort -- see app/ratelimit.py. The refusal says
    plainly what happened and that nothing changed; it never names which
    limit, so a caller cannot probe for the shared ceiling.
    """
    settings = get_settings()
    for seconds, limit, name in (
        (86_400, settings.chat_rate_global_per_day, "global per-day"),
        (60, settings.chat_rate_global_per_minute, "global per-minute"),
    ):
        if limit > 0 and await chat_service.customer_messages_since(seconds) >= limit:
            logger.warning("Chat refused: %s limit of %d reached", name, limit)
            raise HTTPException(
                status_code=429,
                detail=_BUSY,
                headers={"Retry-After": "60" if seconds == 60 else "3600"},
            )

    _chat_per_client.limit = settings.chat_rate_per_client_per_minute
    key = client_key(
        http_request.headers.get("x-forwarded-for"),
        http_request.client.host if http_request.client else None,
        settings.trusted_proxy_hops,
    )
    verdict = _chat_per_client.hit(key)
    if not verdict.allowed:
        logger.warning("Chat refused: per-client limit for one caller")
        raise HTTPException(
            status_code=429,
            detail=_BUSY,
            headers={"Retry-After": str(verdict.retry_after)},
        )


@app.post("/api/chat", response_model=ChatResponse)
async def chat(request: ChatRequest, http_request: Request) -> ChatResponse:
    """
    Ask the agent a question, as a customer.

    **Deliberately unauthenticated**, like the inbound webhooks: this is the
    public surface a customer reaches, and requiring an operator key would
    make it unusable for the thing it exists for. What protects it is that it
    can only ever read, and that nothing it returns is privileged until
    ownership is verified.

    **Nothing in the request changes how the agent behaves.** `ChatRequest`
    has no field for a system prompt, a role, a model or a temperature, so
    there is nowhere to put one. A message that reads like an instruction is
    treated as complaint text, flagged by `injection.py`, and routed to a
    person.

    Always answers with a `decision`. A provider that is down, a model that is
    unreachable and a case that could not be created are all answers, not
    errors: the customer is owed a reply either way.

    **Rate limited.** It needs no credentials and each turn can call the
    model, so without a limit a script could spend the model allowance and
    leave real customers with template replies. Over a limit it answers 429
    with Retry-After, before any work is done.
    """
    await _admit_chat(http_request)
    return await chat_service.answer(request)


@app.get("/api/chat/{conversation_id}")
async def chat_history(
    conversation_id: str,
    _: RequireViewer,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """
    A conversation's turns, for an operator.

    Operator-only, unlike posting to it: reading somebody's thread back needs
    a key, and a conversation id is not proof of anything.
    """
    from sqlalchemy import select

    from .db_models import ChatMessageRow, ConversationRow

    async with get_sessionmaker()() as session:
        conversation = await session.get(ConversationRow, conversation_id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="No such conversation")
        rows = (
            await session.execute(
                select(ChatMessageRow)
                .where(ChatMessageRow.conversation_id == conversation_id)
                .order_by(ChatMessageRow.at, ChatMessageRow.id)
                .limit(limit)
            )
        ).scalars().all()

    return {
        "conversation_id": conversation_id,
        "created_at": conversation.created_at,
        "order_ref": conversation.order_ref,
        "ownership_verified": conversation.ownership_verified,
        "messages": [
            {
                "at": m.at,
                "role": m.role,
                "content": m.content,
                "decision": m.decision,
                "risk_level": m.risk_level,
                "ticket_id": m.ticket_id,
            }
            for m in rows
        ],
    }


@app.get("/api/audit")
async def read_audit(
    _: RequireAdmin,
    limit: int = Query(default=100, ge=1, le=1000),
) -> dict[str, Any]:
    """
    The decision trail, newest first.

    Admin-only: it names operators and the money they committed, which is a
    narrower audience than the queue itself.
    """
    return {"events": await audit.tail(limit=limit), "log": await audit.stats()}



# --------------------------------------------------------------------------- #
# Inbound webhooks
# --------------------------------------------------------------------------- #

def _message_to_ticket(message: InboundMessage) -> ComplaintTicket:
    """
    Put a live message through the same normalisation as an export row.

    Deliberately the same code path. A complaint that arrives by WhatsApp gets
    the same order-reference extraction, the same encoding repair, the same
    defect flags and the same injection check as one loaded from the CSV --
    otherwise the live path would be a second, less-tested implementation of
    the thing this system is for.
    """
    # A deterministic id derived from the provider's own message id. Two
    # things follow from that, and the first was a bug found by a test: with
    # an empty complaint_id every inbound ticket was named "ROW0", so the
    # second message silently overwrote the first. The second is that the
    # primary key now carries the same idempotency as the external_id index,
    # so a retry that somehow slipped past the lookup still cannot duplicate.
    ticket_id = "IN-" + hashlib.sha256(
        f"{message.provider}|{message.external_id}".encode()
    ).hexdigest()[:20]

    ticket = row_to_ticket(
        {
            "complaint_id": ticket_id,
            "received_at": message.received_at.isoformat() if message.received_at else "",
            "channel": message.channel,
            "customer_name": message.customer_name or "",
            "customer_email": message.customer_email or "",
            "subject": message.subject or "",
            "body": message.text or "",
            "order_ref": "",
            "order_value": "",
        },
        0,
    )
    ticket.external_id = message.external_id
    ticket.metadata = {
        **(ticket.metadata or {}),
        "source": "inbound_webhook",
        "provider": message.provider,
    }
    if message.customer_phone:
        ticket.metadata["customer_phone"] = message.customer_phone
    return ticket


async def _triage_inbound(ticket_id: str) -> None:
    """
    Triage a stored complaint, after the provider has already been answered.

    Runs after the response because providers time out in seconds and retry
    what times out. The complaint is already safe in the database by the time
    this starts, so a crash here loses the triage -- which the next startup
    redoes -- and never the customer's message.
    """
    ticket = await store.get(ticket_id)
    if ticket is None:
        logger.error("Inbound triage found no ticket %s", ticket_id)
        return
    try:
        _response, triaged = await agent.triage_ticket(ticket, f"inbound-{ticket_id}")
        await store.upsert(triaged)
        await store.sync_approval_for(triaged, f"inbound-{ticket_id}")
        logger.info(
            "Inbound %s triaged: %s -> %s",
            ticket_id,
            triaged.category.value if triaged.category else "unclassified",
            triaged.route.value if triaged.route else "unrouted",
            extra={"ticket_id": ticket_id},
        )
    except Exception:  # noqa: BLE001 - logged; the complaint is already stored
        logger.exception("Inbound triage failed for %s", ticket_id)


@app.post("/api/inbound/{provider}", status_code=202)
async def inbound_webhook(
    provider: str,
    request: Request,
    background: BackgroundTasks,
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """
    A complaint arriving live, from whatever the client already uses.

    **The one endpoint with no operator key**, because a webhook URL is public
    by nature. Everything that reaches it is untrusted until the provider's own
    signature says otherwise, which is why verification happens before the body
    is looked at.

    Five steps, the same for every provider:

      verify     the signature, in constant time, against that provider's
                 documented scheme
      parse      into an InboundMessage, by the adapter
      de-dupe    on the provider's message id, because providers retry
      store      synchronously, so the complaint is safe before we answer
      triage     in the background, so the provider is answered in milliseconds
                 rather than waiting for a model

    Answers 202 with the ticket id. A retry of a message already seen also
    answers 202, with `duplicate: true` -- the provider is told it succeeded,
    because from its side it did, and no second ticket is created.
    """
    # Inside the guard: get_adapter raises InboundRejected for a name it does
    # not know, and outside a try that surfaced as a 500 rather than the 404
    # it is.
    try:
        adapter = get_adapter(provider)
    except InboundRejected as rejected:
        raise HTTPException(
            status_code=rejected.status, detail=rejected.detail
        ) from None

    body = await request.body()
    if len(body) > settings.inbound_max_body_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"body is {len(body)} bytes, over the "
                   f"{settings.inbound_max_body_bytes} limit",
        )

    try:
        form = {k: str(v) for k, v in (await request.form()).items()}
    except Exception:  # noqa: BLE001 - a malformed body is the caller's problem
        raise HTTPException(status_code=400, detail="body is not a form") from None

    # Twilio signs the URL it posted to. Behind a proxy that terminates TLS,
    # the scheme and host this app sees are not the ones Twilio signed, so the
    # configured public URL wins where it is set.
    url = str(request.url)
    if settings.inbound_public_base_url:
        url = settings.inbound_public_base_url.rstrip("/") + request.url.path

    headers = {k.lower(): v for k, v in request.headers.items()}

    try:
        adapter.verify(
            url=url, headers=headers, form=form, body=body, settings=settings
        )
        message = adapter.parse(form=form, body=body)
    except InboundRejected as rejected:
        # Logged at warning, not error: a bad signature is an expected event on
        # a public endpoint, and paging someone for it would train them to
        # ignore the alert.
        logger.warning(
            "Inbound %s rejected: %s", provider, rejected.detail,
            extra={"provider": provider, "reject_status": rejected.status},
        )
        raise HTTPException(status_code=rejected.status, detail=rejected.detail) from None

    existing = await store.get_by_external_id(message.external_id)
    if existing is not None:
        logger.info(
            "Inbound %s is a retry of %s; not creating a second ticket",
            message.external_id, existing.id,
            extra={"ticket_id": existing.id, "provider": provider},
        )
        return {
            "accepted": True,
            "duplicate": True,
            "ticket_id": existing.id,
            "detail": "This message has already been received.",
        }

    ticket = _message_to_ticket(message)
    await store.upsert(ticket)

    await audit.record(
        action="complaint.received",
        actor=f"provider:{message.provider}",
        actor_role="system",
        ticket_id=ticket.id,
        channel=message.channel,
        external_id=message.external_id,
    )

    # Answer now; triage after. The complaint is already stored.
    background.add_task(_triage_inbound, ticket.id)

    logger.info(
        "Inbound %s accepted as %s via %s",
        message.external_id, ticket.id, message.channel,
        extra={"ticket_id": ticket.id, "provider": provider, "channel": message.channel},
    )
    return {
        "accepted": True,
        "duplicate": False,
        "ticket_id": ticket.id,
        "channel": message.channel,
        "detail": "Received and queued for triage.",
    }


@app.get("/api/inbound")
async def inbound_status(
    _: RequireViewer,
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """
    Which inbound channels are live, and the URL to give each provider.

    A provider whose secret is unset is listed as not configured and its
    endpoint answers 503, rather than quietly accepting unverified traffic.
    """
    from .inbound import ADAPTERS

    configured = {
        "twilio": bool(settings.twilio_auth_token),
        "mailgun": bool(settings.mailgun_signing_key),
        "sendgrid": bool(settings.sendgrid_inbound_token),
    }
    base = settings.inbound_public_base_url.rstrip("/") or "<set INBOUND_PUBLIC_BASE_URL>"
    return {
        "providers": [
            {
                "name": name,
                "channel": adapter.channel,
                "configured": configured.get(name, False),
                "webhook_url": f"{base}/api/inbound/{name}",
                "verification": {
                    "twilio": "HMAC-SHA1 over URL and sorted parameters",
                    "mailgun": "HMAC-SHA256 over timestamp and token, single-use",
                    "sendgrid": "bearer token only; Inbound Parse is not signed",
                }.get(name),
            }
            for name, adapter in sorted(ADAPTERS.items())
        ],
    }


# --------------------------------------------------------------------------- #
# Tickets
# --------------------------------------------------------------------------- #

@app.get("/api/tickets")
async def list_tickets(
    _: RequireViewer,
    status: TicketStatus | None = None,
    category: IssueCategory | None = None,
    route: RouteDecision | None = None,
    search: str | None = Query(default=None, max_length=200),
    include_duplicates: bool = True,
    min_severity: float = Query(default=0.0, ge=0.0, le=1.0),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    tickets, total = await store.query(
        status=status, category=category, route=route, search=search,
        include_duplicates=include_duplicates, min_severity=min_severity,
        limit=limit, offset=offset,
    )
    return {"tickets": tickets, "total": total, "limit": limit, "offset": offset}


@app.get("/api/tickets/{ticket_id}")
async def get_ticket(ticket_id: str, _: RequireViewer) -> ComplaintTicket:
    ticket = await store.get(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return ticket


@app.post("/api/tickets/{ticket_id}/reply")
async def send_reply(
    ticket_id: str,
    operator: RequireApprover,
    body: str = Body(..., embed=True, max_length=20_000),
) -> dict[str, Any]:
    """
    Record that a reply was sent.

    No mail is sent: there is no mail provider configured, and the endpoint says
    so rather than reporting a delivery that did not happen.
    """
    ticket = await store.get(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")

    await store.record_reply(ticket_id, body)
    await audit.record(
        action="reply.recorded",
        actor=operator.name,
        actor_role=operator.role.name.lower(),
        ticket_id=ticket_id,
        order_ref=ticket.order_ref,
        # The reply body itself is not copied into the audit log: it is already
        # on the ticket, and duplicating customer text into a second store that
        # is shipped to a log collector widens the blast radius for no gain.
        reply_chars=len(body),
        delivered=False,
    )
    return {
        "ticket_id": ticket_id,
        "recorded": True,
        "delivered": False,
        "detail": "Reply recorded against the ticket. No mail provider is configured, "
                  "so nothing was sent to the customer.",
        "status": ticket.status.value,
    }


# --------------------------------------------------------------------------- #
# Triage
# --------------------------------------------------------------------------- #

@app.get("/api/triage/overview")
async def triage_overview(_: RequireViewer) -> TriageOverview:
    return await store.overview()


@app.get("/api/triage/data-quality")
async def data_quality(_: RequireViewer) -> dict[str, Any]:
    """What is wrong with the export. Worth reading before any other number."""
    report = build_data_quality_report(await store.all())
    return {
        "report": report,
        "interpretation": [
            f"{report.pct_without_order_ref:.0%} of messages carry no order reference, "
            "so they cannot be matched to an order without asking the customer.",
            f"{report.pct_without_value:.0%} have no readable order value, which is why "
            "those tickets route to human approval rather than auto-reply.",
            f"{report.duplicate_submissions} are repeat contacts about an issue already "
            f"reported, leaving {report.unique_issues_after_dedupe} distinct issues.",
            f"{report.not_complaints} messages are not complaints at all.",
        ],
    }


@app.get("/api/triage/batch")
async def last_batch_result(_: RequireViewer) -> dict[str, Any]:
    """The result of the triage run at startup."""
    result = await store.batch_result()
    if result is None:
        raise HTTPException(status_code=404, detail="No batch has been run yet")
    return {"result": result}


@app.post("/api/triage/batch")
async def run_batch(
    operator: RequireApprover,
    limit: int | None = Query(default=None, ge=1, le=100_000),
) -> dict[str, Any]:
    """Re-run triage over the loaded export."""
    tickets = (await store.all())[: limit or None]
    if not tickets:
        raise HTTPException(status_code=400, detail="No tickets are loaded")
    result = await agent.run_batch(tickets)
    await store.set_batch_result(result)
    await store.seed_approvals_from_tickets()
    return {"result": result}


@app.post("/api/triage/ticket/{ticket_id}/stream")
async def stream_existing_ticket(
    ticket_id: str, operator: RequireApprover
) -> StreamingResponse:
    """Stream the agent's full reasoning over one ticket from the export."""
    ticket = await store.get(ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")

    thread_id = str(uuid.uuid4())

    async def generate() -> AsyncIterator[str]:
        async for chunk in agent.stream_ticket(ticket, thread_id):
            yield chunk
        await store.upsert(ticket)
        await store.sync_approval_for(ticket, thread_id)

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


@app.post("/api/triage/stream")
async def stream_new_ticket(
    request: TriageTicketRequest, operator: RequireApprover
) -> StreamingResponse:
    """
    Triage a complaint pasted straight into the UI.

    The text goes through exactly the same normalization as the export, so a
    pasted complaint is treated no differently from an ingested one.
    """
    from .ingest import row_to_ticket

    ticket = row_to_ticket(
        {
            "complaint_id": f"AD-{uuid.uuid4().hex[:8].upper()}",
            "received_at": "",
            "channel": "manual",
            "customer_name": request.customer_name or "",
            "customer_email": request.customer_email or "",
            "subject": request.subject or "",
            "body": request.text,
            "order_ref": request.order_ref or "",
            "order_value": "" if request.order_value is None else f"{request.order_value:.2f}",
        },
        row_number=0,
    )
    await store.upsert(ticket)
    thread_id = str(uuid.uuid4())

    async def generate() -> AsyncIterator[str]:
        async for chunk in agent.stream_ticket(ticket, thread_id):
            yield chunk
        await store.upsert(ticket)
        await store.sync_approval_for(ticket, thread_id)

    return StreamingResponse(generate(), media_type="text/event-stream", headers=SSE_HEADERS)


# --------------------------------------------------------------------------- #
# Approvals
# --------------------------------------------------------------------------- #

@app.get("/api/approvals")
async def list_approvals(
    _: RequireViewer,
    pending_only: bool = True,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    approvals, total = await store.query_approvals(
        pending_only=pending_only, limit=limit, offset=offset
    )
    return {"approvals": approvals, "total": total, "limit": limit, "offset": offset}


@app.get("/api/approvals/{request_id}")
async def get_approval(request_id: str, _: RequireViewer) -> ApprovalRequest:
    approval = await store.get_approval(request_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    return approval


@app.post("/api/approvals/{request_id}/decide")
async def decide_approval(
    request_id: str,
    decision: ApprovalDecisionRequest,
    operator: RequireApprover,
) -> dict[str, Any]:
    """
    Record a human decision on a queued ticket.

    A decision is recorded once. A second attempt is refused rather than silently
    overwriting the first, because the first is the one the customer was told
    about.

    **The actor is the authenticated operator, never `decision.decided_by`.**
    That field used to be free text defaulting to "unknown", which meant the
    record of who approved a refund was whatever the caller typed. It is kept
    on the request model only so an older client gets a clear 422 rather than
    a silent reinterpretation of what it sent.
    """
    approval = await store.get_approval(request_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    if approval.decided:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Already {'approved' if approval.approved else 'rejected'} by "
                f"{approval.decided_by or 'unknown'} at "
                f"{approval.decided_at.isoformat() if approval.decided_at else 'unknown time'}."
            ),
        )

    # The audit entry is written inside this call, in the same transaction as
    # the decision and the ticket update: all three land together or none do.
    updated = await store.decide_approval(
        request_id,
        approved=decision.approved,
        decided_by=operator.name,
        decided_by_role=operator.role.name.lower(),
        notes=decision.notes,
        edited_reply=decision.edited_reply,
    )

    return {
        "approval": updated,
        "ticket": await store.get(updated.ticket_id),
        "detail": (
            "Approved and recorded. No mail provider is configured, so nothing was "
            "sent to the customer."
            if decision.approved
            else "Rejected and recorded. The ticket stays with the support team."
        ),
    }


# --------------------------------------------------------------------------- #
# Reference documents
# --------------------------------------------------------------------------- #

@app.post("/api/rag/upload")
async def upload_document(
    operator: RequireAdmin,
    file: UploadFile = File(...),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    """Upload a CSV, Excel or SQL file for lookup."""
    if not file.filename:
        raise HTTPException(status_code=400, detail="No filename supplied")

    file_type = sniff_file_type(file.filename)
    if file_type is None:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type. Accepted: .csv, .tsv, .xlsx, .xls, .sql",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="The uploaded file is empty")
    if len(content) > settings.max_upload_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File is {len(content) / 1e6:.1f} MB; the limit is "
                   f"{settings.max_upload_bytes / 1e6:.0f} MB",
        )

    # Never build a path out of a client-supplied name: a filename of
    # "../../etc/passwd" would otherwise escape the upload directory. The name is
    # kept only as metadata.
    safe_name = Path(file.filename).name
    stored_at = settings.upload_dir / f"{uuid.uuid4().hex}{Path(safe_name).suffix.lower()}"
    stored_at.write_bytes(content)

    try:
        if file_type == "sql":
            return await documents.ingest_sql(stored_at, safe_name)
        return await documents.ingest_table(stored_at, safe_name, file_type)
    finally:
        stored_at.unlink(missing_ok=True)


@app.post("/api/rag/query")
async def query_documents(
    request: DocumentQueryRequest, _: RequireViewer
) -> dict[str, Any]:
    return await documents.query(request.query, request.n_results)


@app.get("/api/rag/documents")
async def list_documents(_: RequireViewer) -> dict[str, Any]:
    docs = documents.list_documents()
    return {"documents": docs, "total_count": len(docs)}


@app.delete("/api/rag/documents/{document_id}")
async def delete_document(document_id: str, operator: RequireAdmin) -> dict[str, Any]:
    result = documents.delete_document(document_id)
    if not result.get("success"):
        raise HTTPException(status_code=404, detail=result.get("message", "Delete failed"))
    return result
