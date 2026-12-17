# LOG-002 implementation audit

**Branch:** `feature/LOG-002-production-completion` · **Base:** `main` at `9d3c282d` (PR #8 merged)
**Date:** 17 December 2026
**Method:** read the code, then ran it. Every claim marked *verified* below was produced by an HTTP request or a test run recorded in this document, not by reading a file and inferring.

This is an audit of what exists, written before anything is changed, as Section 0 of the ticket requires. It is deliberately unflattering: the purpose is to find the gap between what the repository claims and what it does.

---

## 0. Executive summary

The repository contains a genuinely substantial system — 9,000 lines of backend across 22 modules, 385 test functions expanding to 635 cases, deterministic routing, prompt-injection detection, operator auth with roles, an approval queue, an audit trail, inbound webhook adapters with real signature verification, and Alembic migrations that apply and reverse on PostgreSQL. None of that is scaffolding; it works and it is tested.

Three findings dominate everything else.

**1. The live site cannot reach a backend. Verified.**

```
$ curl -s -o /dev/null -w "%{http_code}" -X POST https://logisticsops-ai.netlify.app/api/chat \
    -H 'Content-Type: application/json' --data '{"message":"where is my order"}'
404
```

The deployed bundle is `index-eswyo5vt.js`, 348,226 bytes — byte-identical in name and size to a local `npm run build` of `main`, so Netlify did auto-deploy the merge of PR #8. The renderer from that PR is live. But `VITE_API_URL` is not set in the Netlify build, `netlify.toml` contains **zero** redirect rules, and so `API_BASE` is `''` and the app posts to `/api/chat` on the Netlify origin, which serves the 404 page. There is no backend deployed anywhere for it to reach even if the path existed. **The public product is currently non-functional.** It fails honestly — LOG-001 made the error path truthful, so a visitor sees "The service could not be reached" rather than a fabricated answer — but it does not work.

**2. Protected order data is returned before any authorization. Verified.**

```
POST /api/chat  {"message":"status of ORD188600","email":"attacker@evil.example","order_ref":"ORD188600"}

sources: [ { "kind":"order_lookup", "id":"ORD188600",
             "detail":"status delivered", "source":"stub" } ]
```

An unverified caller supplying an arbitrary, unrelated email receives the order's delivery status in the structured response. The prose reply is careful and gives nothing away; the `sources` array does. `ConversationRow.ownership_verified` exists as a column and **is never set to `True` by any code path in the repository** — `grep -rn ownership_verified backend/app/` returns only reads, a default, and a schema field. The gate is inert.

Mitigating fact, stated so the severity is not overstated: `source` is `"stub"`. There is no real order system connected, so no real customer's data can leak today. The control is missing, not breached. It would become a live data breach on the day a real adapter is configured, which is precisely the work Phase 2 orders.

**3. The public site's headline numbers are invented, and inconsistent with each other.**

`src/App.tsx:228` runs the "Process 2,000 Complaints" progress bar off a `setInterval`, starting from a hardcoded `482`. The analytics panel hardcodes 45% / 24% / 15% / 900 / 480, the dashboard shows `resolvedRate = 29.7`, and 25 lines away the memo panel shows "48.2% zero-human touch". Both cannot be true. The code comment at line 220 already admits the bar "is a local animation and always was".

Two further items worth naming here because they are liabilities rather than gaps:

- **`netlify/functions/chat.mjs` accepts a browser-supplied `system` prompt** (`const system = String(body.system || '')`) and forwards it to OpenRouter on the site owner's key. This is the legacy direct-to-LLM path the ticket orders removed. It currently returns 404 on the live site — it appears not to be deployed — but it is in the repository and one build-settings change away from being live.
- **`frontend/node_modules` is tracked: 18,141 files.** `.gitignore` already lists `node_modules/`, but an ignore rule does not untrack what was already committed.

---

## 1. Config defaults (ticket Section 1)

`backend/app/config.py` is 252 lines of `pydantic-settings` with good per-setting commentary. Four of the ten values the ticket specifies already exist with exactly the required defaults — they were added in LOG-001 Phase 1.

| Setting | Required | Present | Actual | Required change |
|---|---|---|---|---|
| `APP_MODE` | `production` | **No** | — | Add; gate stub data and demo auth on it |
| `CUSTOMER_AUTH_MODE` | `otp` | **No** | — | Add; `demo` labelled and refused when `APP_MODE=production` |
| `REFUND_APPROVAL_LIMIT` | 5000 INR | Yes | `refund_approval_limit: float = 5000.0` | None |
| `HIGH_VALUE_ORDER` | 20000 INR | Yes | `high_value_order: float = 20000.0` | None |
| `MAX_LLM_CALLS_PER_QUERY` | 3 | Partial | `max_llm_calls_per_query: int = 3` exists but **nothing enforces it** | Enforce per query, not per process |
| `REQUEST_TIMEOUT_SECONDS` | 15 | Partial | `request_timeout_seconds: float = 15.0` exists; LLM uses its own `llm_read_timeout_seconds = 45.0` | Reconcile the two |
| `BATCH_CONCURRENCY` | 5 | **No** | — | Add and honour in the batch worker |
| `BATCH_TOKEN_BUDGET` | per job | **No** | `llm_budget_usd = 5.0` is process-wide, not per job | Add per-job budget with clean stop |
| `SESSION_TTL_MINUTES` | 30 | **No** | — | Add with customer sessions |
| `OTP_MAX_ATTEMPTS` | 5 | **No** | — | Add with OTP |

`operating_currency` already defaults to `INR`, consistent with the ticket's thresholds.

**Test required:** a test that every setting in this table is readable from the environment and that `APP_MODE=production` with `CUSTOMER_AUTH_MODE=demo` refuses to start.

---

## 2. Phase 1 — audit and production safety

### 2.1 Production website-to-backend connection

| | |
|---|---|
| **Existing** | `src/App.tsx:19` `const API_BASE = (import.meta.env.VITE_API_URL as string \| undefined) ?? ''`; `src/App.tsx:148` `fetch(\`${API_BASE}/api/chat\`)`; 15s timeout; honest error path |
| **File/module** | `src/App.tsx`, `netlify.toml`, `backend/app/main.py:388` |
| **Actual behaviour** | **Verified 404.** No `VITE_API_URL` in the Netlify build, no redirect in `netlify.toml`, no deployed backend |
| **Missing** | A documented production path; CORS restricted to intended origins; a deployed backend |
| **Required change** | Add a Netlify proxy redirect for `/api/*` to the backend origin, or set `VITE_API_URL`. Restrict `cors_origins` away from its `localhost` default. Document both in `DEPLOYMENT.md` |
| **Test required** | A test asserting `netlify.toml` routes `/api/*`; a CORS test that an unlisted origin is refused |

`cors_origins` currently defaults to `"http://localhost:3000,http://localhost:5173"` — safe by accident, since it would refuse the production origin outright.

### 2.2 Legacy direct-to-LLM route

There is **no** `/api/demo-chat` route in `backend/app/main.py` — the 26 routes are listed in §2.6 below and none matches. The legacy path is the Netlify function.

| | |
|---|---|
| **Existing** | `netlify/functions/chat.mjs`, 200 lines: fixed model, 700-token cap, per-IP rate limit, 400/day ceiling, key server-side only |
| **Actual behaviour** | Accepts `body.system` from the browser and forwards it as the `system` message. Returns 404 live, so it appears undeployed |
| **Missing** | The trust boundary. A caller chooses the agent's instructions |
| **Required change** | Delete the function and its `netlify.toml` `[functions]` block. It has no caller: `grep` of `src/App.tsx` finds no reference since LOG-001 Phase 1 repointed the app at `/api/chat` |
| **Test required** | A test asserting no deployable function accepts a caller-supplied system prompt |

### 2.3 Health, readiness, env validation

**Already done, more than the ticket assumes.** `/api/health` (274), `/api/health/live` (310), `/api/health/ready` (323) all exist, and `main.py:86-120` already refuses to start on two conditions: `CORS_ORIGINS=*` with `DEBUG` off, and empty `API_KEYS` with `DEBUG` off. Both raise `RuntimeError` with a message naming the variable and the command to fix it, and neither prints a secret.

`auth.py:80` does define `ANONYMOUS = Principal(name="development (unauthenticated)", role=Role.ADMIN)`, which grants ADMIN to every caller — but it is reachable only when `API_KEYS` is empty *and* `DEBUG=true`, and `debug` defaults to `False`. A first draft of this audit recorded this as an unguarded production hole; that was wrong, and the default is safe.

**The real gap** is that the guard keys on `DEBUG`, a boolean, where the ticket specifies `APP_MODE` with three values — so there is no way to say "this is a test deployment, allow demo auth, but still refuse wildcard CORS", and nothing at all gates *stub order data* or *demo customer auth*, which is what `APP_MODE` is actually for.

**Required change:** add `APP_MODE`; make `production` strict independently of `DEBUG`; refuse `CUSTOMER_AUTH_MODE=demo` under it; gate stub data on it. Keep the existing `DEBUG` guards working. **Test required:** each refusal, and that no message contains a secret.

### 2.4 Repo hygiene

18,141 tracked files under `frontend/node_modules` against 20 real files in `frontend/`. `frontend/.gitignore` does not exist. **Required change:** `git rm -r --cached frontend/node_modules`, add `frontend/.gitignore`, keep both lockfiles, no history rewrite. **Test required:** CI asserts no tracked path matches `node_modules/`.

### 2.5 AI provider reliability

This is the strongest module in the repository. `backend/app/llm.py` (924 lines) already has pooled connections, retry with jitter, a circuit breaker (`llm_circuit_fail_threshold`), a TTL cache, a cost ledger with a budget ceiling, PII redaction, a model failover chain, and 402-latching per model.

| Missing | Required change |
|---|---|
| `MAX_LLM_CALLS_PER_QUERY` unenforced | Count calls per query and stop at the ceiling |
| — | *(An earlier draft of this audit recorded "402 does not fail over" as a defect. That was wrong: `llm.py:476 _chat()` catches `LLMCreditExhausted` and walks `_chain()`. See §6 for what actually happened.)* |
| Response does not say *which* path produced it | Add provenance to `ChatResponse`: live model / deterministic fallback / integration unavailable / escalation |

The last row matters most. `ChatResponse` has `decision`, `risk_level`, `action_status` and `sources`, but nothing distinguishes a model-written reply from a template one. **Verified consequence:** the six live replies in §6 were all templates and nothing in the API said so.

### 2.6 Route inventory

26 routes: health ×3, `/api/metrics`, `/api/config`, chat ×2, `/api/audit`, inbound ×2, tickets ×3, triage ×5, approvals ×3, rag ×4. No customer-facing route other than `POST /api/chat` and `GET /api/chat/{id}` (the latter requires an operator key — correct).

---

## 3. Phase 2 — identity, data, policy

### 3.1 Customer identity and ownership

| | |
|---|---|
| **Existing** | `ConversationRow.ownership_verified` (column, default `False`); `chat.py:278` reads it; `missing_information()` asks for an email or phone when unverified |
| **Actual behaviour** | **Verified:** never set to `True`. Collecting the email is the whole of "verification", and the ticket explicitly says that is not verification. Order data is retrieved and returned in `sources` *before* the check |
| **Missing** | Everything: customer identity, OTP, sessions, session expiry, brute-force protection, rate limiting on sensitive endpoints, ordering of the checks |
| **Required change** | Reorder to identity → ownership → retrieval → policy → eligibility. Add `customers`, `customer_sessions`, `otp_challenges` tables. Email OTP per the ticket's default, `demo` mode for tests. Withhold `sources` for protected facts until ownership passes |
| **Test required** | Protected lookup before verification returns nothing; general questions need no verification; expired session refused; `OTP_MAX_ATTEMPTS` then lockout; conversation of customer A unreachable by customer B |

`auth.py` is operator-only and should stay that way — the ticket requires customer and operator authorization to be separate, and today there is no customer authorization at all to confuse with it.

### 3.2 Order and shipment integration

`OrderSystemAdapter` is a `Protocol` in `backend/app/tools.py:32` with **one** method: `get_order_status`. The ticket requires fourteen.

| Required method | Present |
|---|---|
| `get_order_status` | Yes |
| `get_order`, `verify_order_ownership`, `get_shipment_status`, `get_tracking_information`, `get_carrier_information`, `get_estimated_delivery`, `get_delivery_confirmation`, `get_cancellation_eligibility`, `get_refund_eligibility`, `get_replacement_eligibility`, `get_return_status`, `get_shipment_exceptions`, `get_order_history` | **No — 13 missing** |

`StubOrderSystem` correctly stamps `source: "stub"` on every response and the UI surfaces it. **Required change:** extend the protocol to fourteen methods; label stub output `DEMO DATA`; return `integration_not_configured` when `APP_MODE=production` with no provider; keep the stub to demo/test. **Test required:** production + no provider returns `integration_not_configured` and never a status.

### 3.3 Policies

There is no policy document system. Two things are easy to mistake for one:

- `backend/app/policy.py` (202 lines) is the **deterministic router** — ten numbered rules deciding auto-reply vs approval vs escalation. It is good and must be preserved.
- `backend/app/knowledge.py` (410 lines) is a **Chroma RAG index** over uploaded documents, retrieved by similarity.

Neither has policy IDs, versions, effective or expiry dates, regions, monetary thresholds as data, approval requirements, source documents, or active/inactive state. `grep` for `version|effective|expiry|region|approved` across both files returns only prose in comments. Of the 17 policy areas the ticket lists, **0** are modelled as versioned policy records.

**Required change:** a `policies` table with the ticket's full field set, ingestion and validation, effective-date and region selection, conflict detection, update history, and `sample, not approved` tagging for anything not user-supplied. The agent must name the policy it used. **Test required:** an expired policy is not applied; two conflicting policies are detected; an unapproved policy is refused outside demo mode; no approved policy → clarify or escalate, never invent.

### 3.4 Storage

Seven tables: `tickets`, `approvals`, `replies`, `audit_events`, `conversations`, `chat_messages`, `batch_results`. Two migrations, both verified to apply and reverse on PostgreSQL in LOG-001.

Missing tables for the records the ticket requires to persist: `customers`, `customer_sessions`, `otp_challenges`, `cases`, `actions`, `tool_executions`, `policies`, `integration_events`. Also missing: idempotency keys, and durable storage for policy documents — `knowledge_db_dir` defaults to `backend/rag_db`, a container-local path that does not survive a redeploy.

---

## 4. Phase 3 — decision core

The individual modules exist and are tested: `classify.py` (417), `policy.py` (202), `injection.py` (124), `drafting.py` (913, with the evidence validator), `agent.py` (665), `chat.py` (489). What is missing is the unified flow, and three subsystems.

| Requirement | Existing | Missing |
|---|---|---|
| Unified workflow | `chat.py:226 answer()` covers ~7 of the 18 ordered steps | Identity, ownership, eligibility, action execution, result verification, case creation |
| Intents (14) | `IssueCategory` covers the complaint categories | No intent layer distinguishing information / action / complaint / sensitive |
| Risk levels (5) | `RiskLevel` enum + `risk_from()` | Of the 17 required triggers, the deterministic rules cover roughly half (injection, safety, legal, abuse, high value); chargeback, privacy requests, churn, conflicting policy, suspicious order access are not explicit |
| LLM cannot downgrade escalation | **Already true** — `policy.py` is a pure function on classifier output and the router decides, not the model | Needs an explicit test for AI-vs-deterministic conflict |
| Case management | **Absent.** The approval queue is not a case system | The entire `cases` table, statuses, assignment, notes, history, role-based access, customer-visible case reference |
| Action execution | **Absent** | The whole service, with idempotency keys and truthful statuses |
| Evidence validator | **Exists and is strong** — `drafting.py` checks order refs, dates, carriers, amounts against evidence; 8.9% rejection measured on 60 real complaints | Extend to case status, approval status, action completion, human-review claims |
| Validate before formatting | **Already correct** — LOG-001 placed `normalise_reply()` after the validator deliberately | None |
| Cost control | Ceiling exists as config | Not enforced; p95 latency and tokens/query not reported |

The phrase "Never say a case is assigned, accepted, or resolved unless the backend confirms it" is already the system's governing habit — `ActionStatus.RECORDED_NOT_SENT` exists precisely because no mail provider does. The pattern is right; it needs extending to cases and actions.

---

## 5. Phases 4–6 — verification, UI, channels

### 5.1 Tests and CI

385 test functions → **635 cases, all passing.**

| File | Tests | | File | Tests |
|---|---|---|---|---|
| `test_ingest.py` | 42 | | `test_classify.py` | 27 |
| `test_api.py` | 40 | | `test_llm.py` | 27 |
| `test_drafting.py` | 34 | | `test_inbound.py` | 26 |
| `test_classify.py` | 27 | | `test_agent.py` | 26 |
| `test_policy.py` | 27 | | `test_store.py` | 25 |
| `test_chat.py` | 24 | | `test_formatting.py` | 22 |
| `test_tools.py` | 21 | | `test_auth.py` | 20 |
| `test_injection.py` | 13 | | `test_observability.py` | 11 |

Frontend: 19 renderer blocks (22 cases) in `src/AgentMessage.test.tsx`; 9 blocks (15 cases) in `frontend/src/__tests__/api.test.ts`. **No Netlify function tests.**

Against the ticket's 40 end-to-end scenarios: the building blocks are covered by unit tests, but **0 of the 40 exist as end-to-end scenarios** in the form the ticket specifies (intent → risk → authorization → policy → eligibility → escalation → validation → persistence → no fabricated success).

CI (`.github/workflows/ci.yml`) has four jobs: `backend` (×2 hash seeds), `backend-postgres`, `frontend`, `public-app` (added in PR #8). Missing: Netlify function tests, migration tests as a distinct job, and a tracked-`node_modules` guard.

### 5.2 Public website

Covered in §0.3. Additionally: `src/App.tsx` has no conversation history UI, no new-conversation control, no order-reference input, no case reference display, and five of the seven required states — `Pending Approval`, `Action Completed` are absent from `DECISION_LABEL`.

**Already done in PR #8 and requiring no further work:** reply formatting. `react-markdown` + `remark-gfm`, no `dangerouslySetInnerHTML`, no `rehype-raw`, `rel="noopener noreferrer"`, server-side normaliser in `backend/app/formatting.py` running after the validator and never touching facts, user messages plain text, and tests for normaliser edge cases, raw markers, and `<script>` / `<img onerror>` rendering as text. The deployed bundle contains it. This acceptance item is **PASS** at audit time.

### 5.3 Operations dashboard

`frontend/` is a real console (`App.tsx` 1,270 lines, `api.ts`, `AnalyticsView.tsx`, `ui.tsx`) wired to real endpoints — but **it is not deployed anywhere**, and `netlify.toml` publishes `src/`, not `frontend/`. It has no Cases section and no System Health section, because neither backend surface exists.

### 5.4 Inbound channels

`backend/app/inbound.py` (420 lines) is better than the ticket assumes: Twilio HMAC-SHA1, Mailgun HMAC-SHA256 over timestamp+token, SendGrid bearer, a timestamp tolerance, and a 1 MiB body cap, with 26 tests. No credentials are configured, so every channel must be labelled **unconfigured**. Duplicate prevention and delivery-status tracking are not implemented.

---

## 6. The provider blocker, measured

Stated plainly because several acceptance items depend on it.

```
anthropic/claude-haiku-5.5      → 402 "Insufficient credits. This account never purchased credits."
nvidia/nemotron-3.5-lightning:free → "Rate limit exceeded: free-models-per-day"
```

Six live requests to the real `/api/chat` on a local backend returned complete, correct, well-formed replies — **every one from the deterministic template fallback**. The fallback works as designed. Two consequences:

No claim about live model behaviour can be verified today, including whether the model takes up the `**bold**` the chat prompt permits.

**Failover is not broken.** The log line `Reply drafting fell back to template for chat_...: anthropic/claude-haiku-5.5: {402 ...}` reads as though the chain was never tried, and I first recorded that as a defect. Reading `llm.py:466-505` shows otherwise: `_chat()` catches `LLMCreditExhausted` and walks `_chain()`, and `_chain()` drops models already in `_unusable`. The free model had been latched during the 2,000-ticket startup ingest, so by the time a chat request arrived `usable` was empty and `_chain()` returned `ordered[:1]` — haiku alone — on purpose, "so the error names a model". The chain worked; both ends of it were exhausted. No change required, and the only fix worth making is to the misleading log line, which should name the whole chain it exhausted rather than one model.

Recorded in `docs/BLOCKERS.md` §5.

---

## 7. What must not be broken

Preserve, do not rebuild: `policy.py`'s ten rules and the fact that the LLM cannot override them; `drafting.py`'s evidence validator and its measured 8.9% rejection rate; `llm.py`'s whole reliability stack; `injection.py`'s 12 patterns and delimiter neutralisation; `inbound.py`'s signature verification; `auth.py`'s role ordering; the dedupe work (78.1% recall, 100% precision); all 635 passing tests; and the formatting chain from PR #8.

---

## 8. Open decisions

Two are genuinely the user's; both have a documented default and work proceeds on it.

1. **Backend hosting.** `render.yaml` exists but nothing is deployed, which is why the live site 404s. Default: Render, per the existing blueprint, with the Netlify proxy redirect pointing at it.
2. **Email provider for OTP.** None configured, and OTP cannot be verified end to end without one. Default: build the interface against `CUSTOMER_AUTH_MODE=demo` for tests, ship `otp` as the production default, and mark it unconfigured in `BLOCKERS.md` until a provider exists.

---

## 9. Phase 1 outcome

Recorded after the work, against the findings above. Every line marked *done* was verified by running it.

| Item | Status | Evidence |
|---|---|---|
| Audit written | **Done** | This document |
| `/api/*` routed to the backend | **Done in code; not verified live** | `scripts/netlify-build.sh` writes `dist/_redirects` with the proxy ahead of the SPA fallback; checked locally in all three cases (origin set, unset, `http://` refused) and in CI. Live verification needs a deployed backend — `BLOCKERS.md` §6 |
| CORS for intended origins only | **Done** | The public site no longer needs to be listed at all (same-origin proxy). `render.yaml` and `DEPLOYMENT.md` now say so; `*` is refused in production |
| Legacy direct-to-LLM path removed | **Done** | `netlify/functions/chat.mjs` deleted. CI now fails if any function forwards `body.system` or `body.prompt`; verified that guard fails against `main` (2 matches) |
| Health and readiness | **Already existed** | No change needed — see §2.3 |
| Missing env fails startup safely | **Done** | `Settings.validate_runtime()` collects every problem and `main.py` raises once with all of them. 26 tests in `test_modes.py`, including one that boots the real lifespan and one that no message quotes a secret |
| `APP_MODE`, `CUSTOMER_AUTH_MODE` | **Done (config and refusals)** | `production` refuses demo auth, empty `API_KEYS`, wildcard CORS; `DEBUG=true` cannot relax it. Stub-data gating is defined (`demo_data_allowed`) and consumed in Phase 2 |
| `frontend/node_modules` untracked | **Done** | `git rm -r --cached`: 18,141 files. `frontend/.gitignore` added; lockfiles kept; no history rewritten. CI fails if any dependency directory is tracked; verified it fails against `main` |
| Model/provider metadata | **Done** | `ChatResult.model` records the model that *answered*, which on failover is not the one configured |
| Live model vs fallback vs unavailable vs escalation | **Done** | `answer_source` on every `ChatResponse` and stored on every agent turn (migration `a1c4f7e92b30`) |
| Provider errors never shown to customers | **Done — and a live leak found** | See below |
| Token and latency tracking | **Already existed** | `CallRecord` in `llm.py`; reporting p95 per query is Phase 3 |
| `MAX_LLM_CALLS_PER_QUERY` | **Not done — Phase 3** | Ticket places cost control in Phase 3 |

### A leak found while building the attribution field

`drafting.py` records why a template replaced the model as `f"model unavailable: {exc}"`, and that exception carries up to 300 characters of the provider's raw response — OpenRouter's billing URL, its account message, the model name. The first version of `answer_source_reason` passed that string to the customer. A test written to check the field (`test_the_reason_never_leaks_a_provider_error_to_the_customer`) passed only because the suite runs without a key; driving it with OpenRouter's real 402 body showed the leak. The customer-facing reason now comes from a fixed set of phrases in `chat.py`, an unrecognised internal reason falls through to a vague one, and the raw string is kept where it belongs — `chat_messages.answer_source_detail`, read by operators.

### A test that healed itself

The first PostgreSQL run after the new migration failed 35 tests; every run after passed. Reproduced deliberately by dropping the three new columns from `triage_test`: 35 failures again. Cause: `create_all` never alters an existing table, and `test_store.py` and `test_observability.py` call `drop_all` partway through, so the first run rebuilt the schema for every run after it. `conftest.py` now rebuilds a `TEST_DATABASE_URL` database once at session start; re-verified from a genuinely stale schema (`answer_source` column count 0 before the run): 668 passed. CI never saw it because its PostgreSQL starts empty.

### Migrations

CI now runs `alembic upgrade head`, `alembic check`, `downgrade base`, `upgrade head`, `check` before the PostgreSQL suite. Run locally on a fresh database first: 3 up, no drift, 3 down to 0 tables, 3 up, no drift. On the long-lived development database `alembic check` *does* report drift — a unique index on `tickets.external_id` where the model and the migrations both declare a unique constraint — because that database predates Alembic's adoption. Both enforce uniqueness; it is cosmetic and local, and a database built from the migrations does not have it.

### Corrections to this audit

Two findings in the first draft were wrong and are corrected in place above, with the correction stated rather than silently edited: §2.5 said a 402 skipped the failover chain (it does not — both models were exhausted), and §2.3 said nothing stopped an unauthenticated production deployment (the `DEBUG`-keyed guard did; the default was safe).
