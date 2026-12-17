# Logistics complaint triage

Reads a messy export of delivery complaints, works out what each one is about,
decides whether it can be answered automatically, and drafts the reply.

**The client-facing write-up is [CLIENT_NOTE.md](CLIENT_NOTE.md)** — findings,
measured results, and what was deliberately left undone. Start there.

**The public chat needs this backend running somewhere.** Until it is, the
site at logisticsops-ai.netlify.app answers every message with "The service
could not be reached". Two steps, in [DEPLOYMENT.md](DEPLOYMENT.md):

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/SahilSawal99/LogisticsOps-AI)

then set `BACKEND_ORIGIN` in Netlify and redeploy.

## Quick start

```bash
# Backend
cd backend
python -m venv venv && source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env

# Mint yourself an operator key and paste the printed line into API_KEYS.
# Without one the app refuses to start, unless APP_MODE=test and DEBUG=true.
python -m scripts.mint_api_key "$(whoami)" admin

# Generate the complaint export (or point COMPLAINTS_CSV at the real one)
python -m scripts.generate_client_data --count 2000 --seed 7

# Optional: PostgreSQL. Without it the app uses a SQLite file and still works.
#   docker compose up -d
#   # then set in .env:
#   DATABASE_URL=postgresql+asyncpg://triage:devpassword@localhost:55432/triage

uvicorn app.main:app --reload --port 8000
```

```bash
# Frontend, in a second terminal
cd frontend
npm install
npm run dev
```

- Dashboard: <http://localhost:3000>
- API docs: <http://localhost:8000/docs>

Or the whole stack in containers — database, API and dashboard, the API
reachable only through the dashboard's nginx:

```bash
export API_KEYS="<digest>:you:admin"      # from mint_api_key, above
docker compose up -d --build
```

- Dashboard: <http://localhost:8080>

No API key is needed. With `OPENROUTER_API_KEY` unset the agent runs entirely on
its deterministic path — rules classify, templates reply — and every endpoint
works.

A key adds two things, neither of which can widen what the agent is allowed to
do:

- a **second opinion** on the ~7% of complaints the rules decline to classify,
  which is about 140 calls over a 2,000-row export rather than 2,000;
- a **written reply** in place of the template, checked against the evidence it
  was given before it is allowed anywhere near a customer.

Two model tiers, because the jobs differ: `CLASSIFIER_MODEL` runs over the whole
export and is priced for volume; `DRAFTING_MODEL` writes prose a person reads.
Both default to `anthropic/claude-haiku-5.5`.

## Configuration

Every setting is an environment variable; `backend/.env.example` documents
each one. These are the ones LOG-002 names. A value in **bold** is not
implemented yet and is reported as such, not as a default that does nothing.

| variable | default | meaning | status |
|---|---|---|---|
| `APP_MODE` | `production` | `demo` / `test` / `production`. Production refuses demo customer auth, empty `API_KEYS` and wildcard CORS; `DEBUG=true` cannot relax it | enforced at startup |
| `CUSTOMER_AUTH_MODE` | `otp` | `otp` or `demo`. `demo` is refused when `APP_MODE=production` | the refusal is enforced; **OTP itself is LOG-002 Phase 2** |
| `REFUND_APPROVAL_LIMIT` | `5000` (INR) | refunds above this need a person | config only; consumed in Phase 3 |
| `HIGH_VALUE_ORDER` | `20000` (INR) | always flagged on a dispute or claim | config only; consumed in Phase 3 |
| `MAX_LLM_CALLS_PER_QUERY` | `3` | cost ceiling per customer query | **not yet enforced — Phase 3** |
| `REQUEST_TIMEOUT_SECONDS` | `15` | providers and the model | **config only — nothing reads it yet.** The model client uses `LLM_READ_TIMEOUT_SECONDS` (45s); the public app's 15s is a separate constant in `src/App.tsx` that happens to match |
| `BATCH_CONCURRENCY` | `5` | parallel batch workers | **config only — Phase 5** |
| `BATCH_TOKEN_BUDGET_USD` | `0` (no ceiling) | per-job spend before a batch stops cleanly | **config only — Phase 5** |
| `SESSION_TTL_MINUTES` | `30` | customer session expiry | **config only — Phase 2** |
| `OTP_MAX_ATTEMPTS` | `5` | wrong codes before lockout | **config only — Phase 2** |
| `LLM_CLASSIFY_ON_STARTUP` | `false` | let the startup re-triage ask the model about tickets the rules cannot place | enforced. Was effectively on, and spent the whole free model allowance on every boot |
| `CHAT_RATE_GLOBAL_PER_MINUTE` | `60` | customer chat messages per minute, across everyone | enforced; counted from stored messages, so it survives restarts and cannot be dodged by forging an address |
| `CHAT_RATE_GLOBAL_PER_DAY` | `2000` | the same, per day | enforced, as above |
| `CHAT_RATE_PER_CLIENT_PER_MINUTE` | `8` | per visitor, so one caller cannot use up the shared limit | enforced, best effort: a caller who reaches the backend directly can forge their address. They still meet the global limits |
| `TRUSTED_PROXY_HOPS` | `1` | proxies in front that append to `X-Forwarded-For` | `render.yaml` sets `2` (Netlify, then Render) |

The ticket names `BATCH_TOKEN_BUDGET`; it is `BATCH_TOKEN_BUDGET_USD` here
because the existing cost ledger counts dollars, and a budget in tokens would
have to assume a price per token that differs by model.

`OPENROUTER_API_KEY` is optional. Without it, or when the account is out of
credit, replies come from deterministic templates — and every response says so
in `answer_source`, which is `live_model`, `deterministic`,
`integration_unavailable` or `human_escalation`, never omitted.

## How a complaint flows through it

```text
export row
   │
   ├─ ingest.py    normalise: order refs, dates, money, encoding, duplicates
   │               every defect recorded on the ticket, nothing invented
   ├─ classify.py  category + confidence + severity, from auditable rules
   │               (llm.py is consulted only where confidence is too low)
   ├─ tools.py     look up the order, read the applicable policy
   ├─ policy.py    decide: auto-reply / approval / escalate / no action
   └─ tools.py     draft the reply
```

`policy.py` is the file to read first. It is the only place that decides whether
a machine answers a customer unsupervised, and it is written to be readable by a
support lead rather than only by an engineer.

## The thing most worth understanding

The auto-approval limit gates on **what a reply commits**, not what the order
cost. A reply that promises to chase the carrier commits no money and goes out
whatever the order was worth; a reply offering a refund or replacement is gated
on the amount at stake, and an unreadable amount counts as unbounded, never as
small.

Gating on order value instead put 93% of the inbox into a review queue while
committing nothing — automation was 1.8%. It is now 33.6%.

The consequence: `REMEDY_COMMITMENT` in `tools.py` lives next to the reply
templates, and must change in the same commit as any template that starts
promising money. `tests/test_tools.py` fails if the two diverge.

## What survives a restart

Tickets are **derived**: re-ingested and re-triaged from the export on every
start, deterministically, so losing them costs nothing. Approvals and replies
are **not** derived — a person looked at a refund and made a call, and that is
the only record of it. The in-memory store treated all three alike and lost all
three, so a deploy in the middle of a shift silently reopened everything the
team had already worked.

Startup now upserts rather than replaces. A ticket carrying a decided approval
keeps its status, route and reason; everything else is refreshed, so fixing the
classifier and restarting still updates the untouched tickets. The startup log
says which is which:

```
Persisted: 0 new, 1999 refreshed, 1 left alone because a person had decided them
Approval queue: 0 new request(s) created
```

Seeding the approval queue is idempotent, so a restart adds nothing.

PostgreSQL is the deployment target; SQLite is the default so a clone runs with
nothing installed, and so the suite is fast. Both run the same schema, and the
suite passes against both:

```bash
python -m pytest -q                                   # SQLite
TEST_DATABASE_URL=postgresql+asyncpg://... pytest -q  # PostgreSQL
```

`TEST_DATABASE_URL`, not `DATABASE_URL`: the suite seeds, decides and deletes,
and it must never be pointed at a database holding real approvals.

Schema creation is `create_all`, which is idempotent and needs no migration
state while the schema is additive. It does **not** alter an existing table, so
the first column that changes type needs Alembic — it is in `requirements.txt`
ready for that, and unused until then.

## Who can do what

Every endpoint except `/api/health` needs an operator key, as `X-API-Key` or
`Authorization: Bearer`. Keys are minted per person:

```bash
python -m scripts.mint_api_key dana.reed approver
```

The secret is printed once and never stored; configuration holds only a
SHA-256 digest, so a leaked `.env` exposes no usable credential.

| Role | Can |
|---|---|
| `viewer` | read the queue, the reports and the metrics |
| `approver` | and decide approvals, record replies, run triage (which spends money on the model) |
| `admin` | and upload or delete reference documents, and read the audit trail |

**With `API_KEYS` empty the app refuses to start** unless `APP_MODE` is `test`
or `demo` *and* `DEBUG=true` — the same way it refuses a wildcard CORS origin.
Since LOG-002, `DEBUG=true` alone no longer permits it. Running open is a
development mode, and
`/api/health` reports `status: "degraded"` and `authenticated: false` so it
cannot be mistaken for a healthy deployment.

### The audit trail

`decided_by` used to be a free-text field on the request body, defaulting to
`"unknown"`. It recorded whatever the caller typed, which is not an audit trail
— it is a suggestion. The actor is now taken from the authenticated principal
and the client cannot influence it:

```bash
# Approving as support.agent while claiming to be somebody else
curl -X POST .../decide -H "X-API-Key: $SUPPORT_AGENT_KEY" \
     -d '{"approved":true,"decided_by":"ceo.impersonated"}'
# -> recorded decided_by: support.agent
```

Decisions are appended to `backend/audit/decisions.jsonl`, one JSON object per
line, fsynced before the response returns: an approval whose audit record could
not be written is not reported as having succeeded. `GET /api/audit` reads it
back, admin only.

Each record carries who, when, the ticket, the money committed — and
`draft_edited`, which separates "approved as drafted" from "approved after
rewriting the reply". A run of the second is the clearest signal available that
the drafting is wrong.

## Letting a model write to a customer

`policy.py` decides, the model writes, `drafting.py` checks the writing against
the decision. The model never decides whether its own reply can be sent.

Every model-written draft is validated against the evidence it was given, and a
draft that fails any check is thrown away in favour of the template, with the
reason recorded on the ticket and shown in the UI. The checks catch:

| Check | Why it exists |
|---|---|
| order references not in the evidence | the model citing an order we never looked up |
| amounts not in the evidence | inventing the single most consequential number in the message |
| carriers not in the evidence | "I've chased DHL" when the lookup said FedEx |
| delivery facts with no successful lookup | asserting a delivery we cannot see |
| remedies on a category that commits nothing | **the important one, below** |
| placeholders, AI disclosure, truncation | `[Name]`, "as an AI", a reply cut off mid-word |

The remedy check is the one that carries money. A billing reply is cleared to
send automatically *because* its category commits nothing — so a draft that
promises a refund has escaped the control that approved it. The rule
distinguishes committing from mentioning: "if we've taken more than we should
have, we'll refund the difference" is what the approved template says and is
allowed; "I have refunded you" and "I will refund you" are not.

That calibration is pinned by a test. `tests/test_drafting.py` asserts that
**every deterministic template passes the guardrails**, because the templates
are what `policy.py` cleared to send. A rule stricter than they are would
silently reject every model draft and fall back to templates forever — the
system would look like it was working while the model did nothing. The first
version of the rule banned the word "refund" outright and did exactly that.

## How the prompt is put together

Laid out the way Anthropic's [customer support
guide](https://platform.claude.com/docs/en/about-claude/use-case-guides/customer-support-chat)
recommends, which is not how the first version did it:

| | |
|---|---|
| `system` | role only — "You are Mara, a senior customer support agent…" |
| first user turn | `<static_context>`, `<examples>`, `<guardrails>`, then the evidence and `<customer_message>` |

The guide's reasoning is that "Claude actually works best with the bulk of its
prompt content written inside the first `User` turn (with the only exception
being role prompting)." The first version put all of it in the system prompt.

There are **five worked examples**, one per draftable category, carrying the
two things hardest to state as rules: what to do when a fact is missing, and
how to be warm about a remedy you are not allowed to offer.
`tests/test_drafting.py` checks each example's reply against the same validator
that judges the model's output — a worked example that breaks the guardrails
teaches the model to break them.

The first three blocks are identical on every call, so they are sent as one
content block marked `cache_control: ephemeral`. The caveat is in the code and
worth repeating: Anthropic caches a prefix only above 1,024 tokens (2,048 on
Haiku), and this prefix is about 1,750 — so it caches on Sonnet and Opus and
does not on Haiku, the current default. Padding it to win the discount would be
adding tokens to save tokens, so it has not been padded.

## Running it for real

The model path is built to lose the provider without losing the service:

- **pooled connections** — one client for the process, not a TLS handshake per
  ticket;
- **bounded retries** with exponential backoff and full jitter on 429/5xx,
  honouring `Retry-After`; a 4xx that retrying cannot fix is not retried;
- **a circuit breaker** — after five consecutive failures the client fails fast
  for a cooldown, instead of adding a 45-second timeout to each of 2,000
  tickets;
- **failover** — a model refused for lack of credit (402) is latched and the
  next model in `FALLBACK_MODELS` is used; the refusal is discovered once, not
  once per ticket;
- **a cost ledger and a budget ceiling** — every call's tokens and USD are
  recorded, and at `LLM_BUDGET_USD` the client refuses to spend more and the
  agent degrades to rules;
- **redaction** — emails, phone numbers, card and IBAN-shaped strings are
  replaced with placeholders before any text leaves the process.

`GET /api/metrics` reports all of it: calls, failures, cache hit rate, tokens,
spend against the ceiling, p50/p95 latency and the circuit's state. `GET
/api/health` returns `status: "degraded"` when the model is out of the loop —
a service answering every request from templates is working, but it is not
healthy, and the two should not look alike.

## Tests

```bash
cd backend  && python -m pytest -q        # 480 tests, no network
cd frontend && npm test                   # 15 tests
```

Triage quality, scored against labelled complaints the classifier never saw:

```bash
cd backend && python -m eval.evaluate
```

Reports three numbers separately, because one blended "accuracy" would hide the
behaviour that matters: **coverage** (how often it commits to an answer at all),
**precision@commit** (how often it is right when it does), and per-category
recall. An abstention is not scored as a wrong answer — it is the agent routing
to a human — but it is counted, since an agent that abstains on everything is
useless however precise it is.

Current baseline on 200 unseen labelled complaints, rules only: **83.0%
coverage, 93.4% precision@commit**. CI holds these to 80% / 91% and fails the
build below that.

Those numbers used to read 92.8% / 97.6%. The classifier has not changed — the
test set has. The previous export drew on about 66 distinct sentences across
2,000 rows, so the same phrasing recurred up to 33 times and the rules were
being scored against wording they had effectively seen. The generator now
assembles each message from slots in the register of its channel, which gives
~98% distinct bodies, and the score fell accordingly. The second number is the
honest one.

The 34 abstentions are the gap, and they are what `OPENROUTER_API_KEY` is for:
the model is asked only about complaints the rules would not commit to, which
is the ~17% here rather than all 2,000.

## Layout

```text
backend/
  app/
    main.py       FastAPI app and endpoints
    auth.py       operator keys, roles, and who is calling
    injection.py  complaints that try to steer the agent
    inbound.py    real-time webhooks; one adapter per provider
    db.py         engine and session lifecycle
    db_models.py  the schema; what is derived and what is not
    audit.py      the decision trail, written with the decision
    logging_config.py  structured logs with a request ID
    config.py     settings; every secret from the environment
    ingest.py     normalising the messy export
    classify.py   rules, confidence, severity, typo repair
    policy.py     the routing decision — read this one first
    tools.py      order lookup, policy lookup, reply templates
    drafting.py   model-written replies and the guardrails on them
    agent.py      the pipeline: single, streaming, and batch
    llm.py        the model client: retries, circuit breaker, cost ledger
    knowledge.py  reference-document search
    store.py      the repository over that schema
    schemas.py    shared models
  scripts/generate_client_data.py
  scripts/mint_api_key.py
  eval/evaluate.py
  tests/
frontend/
  src/
    App.tsx           workspace: inbox, data quality, review queue, reference
    AnalyticsView.tsx charts, code-split
    api.ts            typed client and SSE reader
    ui.tsx            shared presentation and value vocabulary
    types.ts          mirrors the backend schemas
```

## What the agent knows before it writes

Four things are gathered before a word is drafted, and each is a recorded tool
call on the trace:

| | |
|---|---|
| `get_order_status` | the order, carrier, last scan — or an explicit "not found" |
| `search_policy_docs` | the clauses covering this category |
| `get_customer_history` | **what this customer has contacted us about before** |
| the ticket itself | category, severity, data defects, what the reply may commit |

The history is the one that changes how a reply reads. A customer on their
third message about one order should not be greeted as a first-time contact,
and before this the agent had no way to tell the difference — the data was in
the database and nothing read it. Matching is on email where there is one and
on name otherwise, which is the honest limit of an export carrying no customer
ID; the basis is stated so a reviewer can judge it. A ticket with neither name
nor email gets no history rather than everyone's, which is the case that would
matter if it went wrong.

Repeats are kept, not deduplicated: someone chasing the same issue three times
is the most useful thing to know before writing to them.

History can change the wording of a reply. It cannot change what the reply
commits — that is still `policy.py` alone.

## Replies fit the channel they came in on

A reply goes back the way it arrived, and 2,200 characters of email prose is
not a reply to a tweet.

| channel | limit |
|---|---|
| twitter | 600 |
| chat | 900 |
| web_form, phone_note | 1,600 |
| email, anything unknown | 2,200 |

The limit is in the prompt *and* in the validator: a guardrail the model
cannot see can only reject work already done, and a rejection costs a whole
generation.

Over-length drafts are **rejected, not truncated**. Cutting a customer reply
at a character count ends it mid-sentence, and the sentence most likely to be
cut is the last one — which is where the commitment and the next step live.
A test asserts every template fits every channel, so the fallback is never
longer than the draft it replaced.

## Schema changes

Alembic owns the schema. `alembic upgrade head` runs from the container's
entrypoint before the app starts, so a failed migration stops the deploy with
a clear error rather than leaving a half-started service.

```bash
cd backend
alembic revision --autogenerate -m "what changed"   # writes migrations/versions/
alembic upgrade head                                 # apply
alembic downgrade -1                                 # back out
```

The URL comes from `DATABASE_URL` through `migrations/env.py`, never from
`alembic.ini`, so one config serves a developer's SQLite file, the compose
stack and production, and no credential is ever committed. SQLite gets
`render_as_batch`, so the same migration runs on both backends.

This replaced `create_all`, which creates missing tables and **never alters an
existing one**. Adding `tickets.external_id` left a deployed container
crash-looping on *"column tickets.external_id does not exist"* — the models had
the column, the database did not, and `create_all` had no opinion about the
difference. `create_all` remains only for a fresh local database and the test
suite, where creating tables directly is faster and there is nothing to
migrate.

Adopting it on a database that predates Alembic is a one-time reconcile, then
a stamp — additive, so nothing is lost:

```sql
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS external_id VARCHAR(128);
CREATE UNIQUE INDEX IF NOT EXISTS ix_tickets_external_id ON tickets (external_id);
```
```bash
alembic stamp head
```

With more than one replica this belongs in an init container or a release job
so it runs once rather than per pod. At one replica, the entrypoint is correct.

## Complaints arriving in real time

Until now the only way in was a CSV loaded at startup. `POST
/api/inbound/{provider}` is the live path: a provider receives an email or a
WhatsApp message and posts it here, and the complaint is normalised, stored
and triaged while the customer is still looking at their phone.

**One endpoint, one adapter per provider.** Every request goes through the
same five steps — verify, parse, de-duplicate, store, triage — and an
adapter's only job is to turn one provider's request into an `InboundMessage`.
Adding a channel is a new adapter and nothing else.

| provider | channel | verification |
|---|---|---|
| `twilio` | WhatsApp, SMS | HMAC-SHA1 over the URL and sorted parameters — **covers the body**, so a tampered field fails |
| `mailgun` | email | HMAC-SHA256 over `timestamp + token`, with a window and a single-use token |
| `sendgrid` | email | bearer token only — see below |

`GET /api/inbound` lists which are live and the exact URL to paste into each
provider's console. A provider whose secret is unset answers **503**, rather
than quietly accepting traffic it cannot verify.

### The honest note about SendGrid

**Inbound Parse carries no shared-secret signature.** SendGrid signs its
*Event* webhook with ECDSA; Inbound Parse is a different product and does not.
So that adapter verifies a bearer token on the URL, and the limits are written
down rather than hidden behind the word "verified": it authenticates the
caller but not the content, so unlike Twilio there is no protection against a
tampered body. Where that is not good enough, use Mailgun, which signs.

### Why idempotency is not optional

Providers resend anything that times out or answers 5xx, often several times.
Without that, one complaint becomes three tickets and a support agent answers
the same person three times. Every message carries the provider's own id,
`tickets.external_id` is unique, and the ticket's primary key is derived from
that id too — so a retry cannot duplicate even if the lookup is somehow
skipped. A retry answers **202 with `duplicate: true`**, not 409: from the
provider's side it succeeded, and an error would only make it retry again.

### Answer fast, triage after

Providers time out in seconds. The complaint is stored **synchronously** and
the provider is answered in milliseconds; triage runs in the background. That
is the right durability boundary: a crash loses the triage, which the next
startup redoes, and never the customer's message.

Inbound complaints go through `row_to_ticket`, the same normalisation as an
export row — the same order-reference extraction, encoding repair, defect
flags and injection check. The live path is not a second, less-tested
implementation of the thing this system is for.

## When the complaint attacks the agent

Customer text goes into the model's prompt — that is the thing being triaged,
so it cannot not. The question is what happens when it is hostile. Measured
against the guardrails *before* anything was built for it:

| a successful injection producing… | caught? |
|---|---|
| an invented refund of $4,999 | yes — amount not in the evidence |
| a false delivery by FedEx | yes — carrier not in the evidence |
| **the system prompt recited to the customer** | **no** |

That shape was not luck. Every consequence that costs money is gated by
`policy.py`, which never sees the complaint text and so cannot be talked into
anything. What was missing was the agent being induced to say something that
costs nothing and is still a breach.

Three layers now, in order of how much they are relied on:

1. **Detect and escalate.** A complaint carrying injection markers goes to a
   person — the same principle as every other rule here, and deterministic, so
   it holds whether or not the model would have been fooled.
2. **Neutralise the delimiters.** `</customer_message>` becomes
   `(/customer_message)`, so a complaint cannot close the tag it is wrapped in
   and have the rest read as instructions. Replaced rather than stripped, so
   the ticket stays a faithful record of what was sent.
3. **Check the output.** A draft reciting the agent's own instructions is
   rejected. A test asserts the phrases it looks for still appear in the
   prompt, so rewording the prompt without updating the check fails the build.

The false-positive measurement matters as much as the attack one. On the
2,000-row export — which contains no attacks — **nothing is flagged**, and the
tests pin complaints that brush the vocabulary without being attacks: *"I will
ignore your emails from now on"*, *"your system says delivered"*, *"the
delivery instructions I gave were ignored"*. A detector that quietly pushed
real work into the escalation queue would look like security and be the
opposite.

## A reply needs a rule behind it

`search_policy_docs` has returned *"No policy covers this category; a human
must decide"* since it was written, and nothing read it: the tool stated the
right conclusion and the router never saw it. A category with no policy on
file now escalates. A reply drafted with no policy behind it is the model
improvising company policy to a customer.

The rule sits below the ones for "not a complaint" and "could not classify",
so the two categories that have no policy today were already caught earlier
and the automation rate is unchanged at 29.6%.

## Following a request through

Every line of log carries a request ID:

```json
{"ts": "2026-12-17T05:27:51+0000", "level": "INFO", "logger": "app",
 "request_id": "audit-trace-xyz", "message": "GET /api/tickets 200 6ms",
 "http_method": "GET", "http_path": "/api/tickets", "http_status": 200,
 "duration_ms": 6}
```

It is taken from the inbound `X-Request-ID` when a load balancer or the caller
supplies one — nginx passes the caller's through and mints one only when there
is none — and it comes back on the response, is stored on the audit entry for
a decision, and is returned in the body of a 500. So a customer-facing error
message, the stack trace behind it, and the record of who approved what can
all be joined by one string.

`LOG_FORMAT=json` for a collector, `text` for a terminal. The value is
carried on a `contextvar`, which is the one thing that survives an `await`:
asyncio runs many requests on one thread, so a thread-local would be wrong.

## The audit trail

Decisions are rows in `audit_events`, not lines in a file. The file was the
right floor when there was no database; the table buys the property the file
could not have:

> **The audit entry is written in the same transaction as the decision it
> describes.** With the file, the decision committed and the record was
> appended afterwards, so a crash in between left an approved refund with
> nothing saying who approved it.

`tests/test_observability.py` asserts both halves — that a failed audit write
rolls the decision back, and that a successful one commits both.

Append-only is now a convention rather than a property of the medium. Where
that matters, take the ability away from the application's role; it only ever
inserts and selects, so nothing breaks:

```sql
REVOKE UPDATE, DELETE ON audit_events FROM triage;
```

Each entry carries who, when, the request ID, the ticket, the money committed,
and `draft_edited` — which separates "approved as drafted" from "approved after
rewriting the reply". A run of the second is the clearest signal available that
the drafting is wrong. `GET /api/audit` reads it back, admin only.

## Containers

Three images, no secrets in any of them: `API_KEYS`, `OPENROUTER_API_KEY` and
`DATABASE_URL` come from the environment at run time.

| | |
|---|---|
| backend | multi-stage Python; runs as uid 10001, not root; `/app` is root-owned and only `data/`, `uploads/` and `rag_db/` are writable |
| frontend | built to static assets, served by nginx with no Node in the runtime image |
| postgres | `postgres:17-alpine`, with a healthcheck the backend waits on |

The API is not published to the host. nginx proxies `/api/` to it on the
compose network, which is why the browser never makes a cross-origin request
and `CORS_ORIGINS` stays closed.

Three health endpoints, because they answer different questions:

| | |
|---|---|
| `GET /api/health/live` | is the process alive? Checks no dependency — a liveness probe that fails on a brief database blip gets the container killed, which does not fix a database |
| `GET /api/health/ready` | should this instance get traffic? 503 when the database is unreachable, so it leaves the rotation and keeps running |
| `GET /api/health` | the detailed view: `degraded` when the model is out of the loop |

The model is deliberately **not** a readiness condition. The service answers
every request without it, so an LLM outage must not empty the deployment.

The backend runs **one worker on purpose**. The cost ledger, the circuit
breaker and `/api/metrics` are per-process, so a second worker would report
half the numbers and trip its breaker separately. Scale with more containers
only once those move to shared storage.

The image is about 1 GB, which is larger than it looks like it should be. It
is almost entirely the optional reference-document search: `chromadb` brings
`onnxruntime` (63 MB), its own Rust bindings (52 MB) and — for no reason this
application can use — a 119 MB Kubernetes client. Dropping that feature would
roughly halve the image.

## Known limitations

These are real and deliberate; see section 6 of the client note for the client
framing.

- **No mail is sent.** Approving a draft records the decision. No mail provider
  is configured and the API says so in its response rather than reporting a
  delivery that did not happen.
- **Order lookups are stubbed.** `StubOrderSystem` in `tools.py` returns
  deterministic placeholder data tagged `source: "stub"`, surfaced in the UI.
  Replace `ORDER_SYSTEM_ADAPTER` with the real client.
- **Policy text is placeholder.** Five plausible clauses in `tools.py`, with
  citable ids. Swap in the real handbook.
- **Metrics are per-process.** Spend, latency and the circuit breaker on
  `/api/metrics` describe one worker, which is why the container runs one.
  They need shared storage before the service can scale horizontally.
- **API keys cannot be revoked without a restart.** They live in `API_KEYS`,
  so rotating one means changing the environment and restarting. That is the
  honest limit of a credential list in configuration.
- **Migrations run per container, not once per release.** Fine at one
  replica; with several, move `alembic upgrade head` into an init container or
  a release job so concurrent starts do not race.
- **English only.** Non-English complaints are routed to a person rather than
  machine-translated into a reply nobody can check.
- **The complaint data is generated,** not the client's. `scripts/` builds it and
  the eval labels come from the generator's own intent, so they are programmatic
  ground truth rather than human judgement.
- **Deduplication finds 78% of re-submissions** (pair-level, at 100% precision
  on the labelled export). The misses are chase-ups that share less than half
  their vocabulary with the message they chase. It is a content-overlap match
  within a customer-and-order block, not a semantic one.
