# LOG-001 audit

Written before any code changed, against `main` @ `ca6d5d92`.

The short version: more of this ticket already exists than the ticket assumes,
and the single biggest item — "wire the website chat to the actual FastAPI
backend" — is entirely missing. The public site has never spoken to the
backend at all.

---

## 1. What is already built and working

These are not aspirational. Each is covered by tests that run in CI against
both SQLite and PostgreSQL.

| Ticket asks for | Status | Where |
|---|---|---|
| Deterministic risk rules the LLM cannot override | **done** | `app/policy.py` — one pure function, LLM never sees it |
| Independent validator of model claims | **done** | `app/drafting.py` — regex/evidence checks, not an LLM |
| Escalation to a persistent DB record | **partial** | `approvals` table; schema differs from the ticket's `cases` |
| `OrderSystemAdapter` interface + demo adapter | **done** | `app/tools.py` — `Protocol` + `StubOrderSystem`, tagged `source: "stub"` |
| Policy retrieved before a policy answer | **partial** | `app/tools.py` `POLICIES`; flat dict, no versioning |
| Operator roles (viewer/approver/admin) | **done** (Phase 6 stretch) | `app/auth.py` |
| Structured logs with request IDs | **done** (Phase 6 stretch) | `app/logging_config.py` |
| Health + readiness endpoints | **done** (Phase 6 stretch) | `/api/health`, `/api/health/live`, `/api/health/ready` |
| Secrets only in env, never the browser | **done** | `.env` gitignored; verified no key in any bundle |
| Persistence across restarts | **done** | PostgreSQL + Alembic; approvals survive a deploy |
| Migrations | **done** | `backend/migrations/`, run from the container entrypoint |
| CI across layers | **partial** | backend ×2 hash seeds, backend-postgres, frontend; **root app and Netlify functions are not covered** |
| Prompt-injection detection | **done** | `app/injection.py` — detect, neutralise, escalate |
| Audit trail | **done** | `audit_events`, written in the same transaction as the decision |

**488 backend tests** currently pass. The ticket says not to weaken them; they
stay.

---

## 2. What is missing, mocked, or disconnected

### 2.1 The website is not connected to the backend — P0, Phase 1

This is the headline finding.

```
src/App.tsx  ->  fetch('https://openrouter.ai/api/v1/chat/completions')   // visitor's own key
             ->  fetch('/api/demo-chat')                                  // Netlify function -> OpenRouter
```

Neither path touches the FastAPI backend. The public site at
`logisticsops-ai.netlify.app` is a **self-contained demo**: it talks straight
to a model, and when that is unavailable it falls back to canned Markdown
answers that assert things like "Automated Triage Complete", "$10 credit",
"Opened Carrier Investigation & Hold". Those are exactly the "canned replies
that claim success" the ticket says to remove.

There are **two separate frontends** in this repository, which is not obvious:

| | what it is | deployed? | talks to backend? |
|---|---|---|---|
| `src/` (root) | the demo described above | **yes**, Netlify builds it | no |
| `frontend/` | the real operations console | no | yes |

Netlify builds the root app. So the thing the public sees and the thing that
is wired up are different programs.

### 2.2 No conversation state — P0, Phase 1

No `conversation_id` anywhere in the backend, the demo, or the console. Every
request is standalone. Multi-turn context does not exist.

### 2.3 Response shape does not match the ticket — P0, Phase 1

The triage endpoint returns `AgentResponse`: `route`, `route_reason`,
`draft`, `evidence`, `thoughts`. The ticket requires `conversation_id`,
`answer`, `decision`, `risk_level`, `sources`, `retrieved_at`, `escalation`,
`needs_more_information`, `action_status`. The underlying information mostly
exists; the contract does not.

`decision` ∈ {`answered`, `escalated`, `needs_more_info`, `unavailable`} has
no equivalent. `RouteDecision` is close but means "who handles this ticket",
not "what happened to this query".

### 2.4 No ownership verification — P0, Phase 3, and a real security hole

Nothing checks that the person asking about an order is entitled to it. An
order reference alone is treated as sufficient. Anyone who guesses or finds a
reference can retrieve the customer's name, email, order value and complaint
text. The ticket is explicit that an order ID is not proof of identity, and it
is right.

### 2.5 Policies are not versioned — P0, Phase 2

`POLICIES` is a flat `dict[str, dict[str, str]]` with `category` and `text`.
No version, effective date, region, conditions, exceptions, approval
requirement, source or last-updated. There is therefore no way to detect an
outdated or conflicting policy, which the ticket requires as an escalation
trigger.

### 2.6 Actions are not modelled — P0, Phase 4

There are no actions. `record_reply` stores text; approving a case updates a
status. There is no refund request, replacement request, cancellation or
carrier investigation, and so no authorization check, eligibility check,
approval check, idempotency key or stored result per action. Idempotency
exists only for inbound webhooks (`tickets.external_id`).

### 2.7 Config is the wrong currency and shape — P0

| ticket | current |
|---|---|
| `REFUND_APPROVAL_LIMIT` 5000 INR | `MAX_AUTO_APPROVAL_VALUE` 50.0, currency from the row (USD) |
| `HIGH_VALUE_ORDER` 20000 INR | absent |
| `MAX_LLM_CALLS_PER_QUERY` 3 | absent (there is a retry cap, which is different) |
| `REQUEST_TIMEOUT_SECONDS` 15 | 5s connect / 45s read |

Always-escalate triggers: legal, safety, churn and prompt injection are
covered. **Chargeback, payment dispute, abusive language and requests for
another customer's data are not** distinct triggers today.

### 2.8 No rate limiting on the API — Phase 5

The Netlify demo function rate-limits per IP. The FastAPI app does not.

### 2.9 Escalation records are not "cases" — Phase 3

`approvals` has `request_id`, `ticket_id`, `action_type`, `reason`, `value`,
`decided`, `decided_by`. The ticket wants `case_id`, category, risk level,
evidence, policy refs, AI recommendation, required human action, and a status
of {open, pending_review, assigned, in_progress, resolved, rejected}. There is
no deduplication of repeated requests and no customer-visible case reference.

### 2.10 CI does not cover every layer — Phase 5

Covered: backend (two hash seeds), backend against PostgreSQL, `frontend/`
tests and build. **Not covered:** the root app's build (the one that actually
deploys), the Netlify function, and a migration check.

---

## 3. Security issues found

| | severity | note |
|---|---|---|
| No ownership verification | **high** | an order reference returns another person's data |
| No API rate limiting | medium | an authenticated key can run up model spend; unauthenticated callers can hammer `/api/health` |
| Canned replies claiming completed actions | medium | the demo asserts refunds and investigations that never happened |
| `node_modules` committed (18k files) | low | not a vulnerability, but it ships dependency code nobody reviews |
| Netlify `OPENROUTER_API_KEY` holds 366 chars | low | not a leak; the value is malformed, so the demo cannot answer live |

Checked and clean: no secrets in any bundle or tracked file; CORS refuses `*`
unless `DEBUG`; the app refuses to start unauthenticated with `DEBUG=false`;
webhook signatures verified per provider.

---

## 4. Plan

Phases run in order. Each ends with the full suite green and a commit.

**Phase 1 — connect the real flow.** A `POST /api/chat` on FastAPI taking
`{conversation_id?, message, order_ref?, email?}` and returning the ticket's
response shape. `conversations` and `messages` tables. Trusted instructions
stay server-side; anything role-like from the browser is ignored. Point the
root app at it, delete the canned success replies, handle loading/error/
timeout/retry, and show `decision`.

**Phase 2 — grounding.** Extend `OrderSystemAdapter` with shipment, tracking,
carrier, ETA and eligibility. Keep `StubOrderSystem` as the labelled demo
adapter; in production with no provider configured, return `unavailable`
rather than stub data. Versioned policy store with effective dates and
regions; escalate on missing, outdated or conflicting policy. Every fact
carries `source` and `retrieved_at`.

**Phase 3 — risk and escalation.** Extend `policy.py` with the ticket's
categories and four levels, keeping it deterministic and LLM-proof. Ownership
verification: order reference **plus** a matching email or phone. A `cases`
table with the ticket's fields, statuses and deduplication, returning a
customer-visible reference. If case creation fails, say so and do not claim
escalation.

**Phase 4 — validation and actions.** Extend the existing validator to the
new claim types. An `actions` table with authorization, eligibility, approval,
idempotency key and stored result. Success claimed only after a confirmed
result; otherwise `unavailable` or `approval_required`.

**Phase 5 — tests and CI.** The 30 scenarios as an end-to-end suite, plus
ownership, idempotency, rate limiting, CORS, leak checks, migrations and
production builds. Extend CI to the root app, the Netlify function and a
migration check.

**Phase 6** only if 1–5 are green. Much of it already exists.

### Risks to this plan

- **The 30 scenarios are the real deliverable.** Scoring is on hidden queries,
  so breadth of safe deferral matters more than any single feature.
- **Currency.** Switching to INR touches the policy gate, the UI and the
  generated data. The limits become config; the existing export stays USD and
  is labelled as such rather than silently relabelled.
- **Two frontends.** Phase 1 says "the website". I read that as the deployed
  one, `src/`. The console in `frontend/` already works and is not in scope
  beyond keeping it passing.
- **No real order provider exists.** Per the ticket, the interface is built
  and production fails safe. Recorded in `docs/BLOCKERS.md`.
