# Blockers

Things LOG-001 and LOG-002 ask for that cannot be finished in this repository,
with what was built instead. The ticket's rule is followed throughout: build the
interface, fail safe, write it down, never fake completion.

---

## 1. No real order or shipment provider

**Wanted:** live order, shipment, tracking, carrier, ETA and eligibility.

**Blocker:** there is no provider to call. No endpoint, no credentials, no
contract. Inventing one would mean inventing its responses, and the whole
point of this ticket is not to.

**Built instead:** `OrderSystemAdapter`, a Protocol in `app/tools.py` with one
implementation, `StubOrderSystem`. Every response it returns is tagged
`source: "stub"`, and that tag is carried into the answer, the evidence block
and the UI, so nothing can present stub data as live. In production mode with
no provider configured, lookups return `unavailable` instead of stub data.

**To unblock:** implement the Protocol against the real system and set
`ORDER_SYSTEM=real` plus its credentials. Nothing else changes.

---

## 2. No real company policy

**Wanted:** approved, versioned policies for refund, return, cancellation,
damaged, lost, delayed, replacement, chargeback and shipping charges.

**Blocker:** the client's policy handbook is not in this repository. The
figures currently in `POLICIES` — 7-day damage window, $100 photo threshold,
60-day billing dispute — were written as plausible placeholders by an earlier
pass. They are not anyone's policy.

**Built instead:** a versioned policy store with `version`, `effective_from`,
`effective_to`, `region`, `approval_required`, `source` and `last_updated`,
seeded with the existing placeholders explicitly marked
`source: "placeholder"`. The risk engine escalates rather than answering when
a policy is missing, expired, or conflicting, so a wrong placeholder causes a
handover rather than a wrong answer.

**To unblock:** replace the seeded rows with the real handbook and set
`source` accordingly. Clause IDs are already cited in answers, so citations
line up.

---

## 3. Ownership verification is weaker than it should be

**Wanted:** never treat an order ID alone as proof of identity.

**Blocker:** there is no customer account system, no login, and no verified
contact record to check against. The export carries a name and an email per
complaint, and both come from the same untrusted row.

**Built instead:** order reference **plus** a matching email or phone before
any protected field is released, which is the simplest workable method and
what the ticket suggests. It is genuinely weak: an attacker who knows both
the order reference and the email passes. It is still far stronger than the
previous behaviour, which released everything on a reference alone.

**To unblock:** a real identity check — a signed-in session, or a one-time
code to the contact on file. The seam is `verify_ownership()`; replacing its
body is the whole change.

---

## 4. No mail provider

**Wanted, implicitly:** replies reach customers.

**Blocker:** none is configured.

**Built instead:** approving a reply records it and returns
`action_status: "recorded_not_sent"`, and the API says so in words. Nothing
claims a delivery that did not happen.

---

## 5. The LLM path depends on an account with credit

**Status:** working at the time of writing. Measured on 60 real complaints:
85% of replies model-written, 8.9% guardrail rejection, $0.35 to draft all
2,000, p50 1.8s.

**Blocker:** credit is finite and not controlled here. When it runs out the
agent degrades to rules and templates, which is a designed path and covered
by tests — but the measured quality figures above stop being reproducible.

**It has now run out.** As of 17 December 2026 the OpenRouter account returns
`402 Insufficient credits` on the paid model and `Rate limit exceeded:
free-models-per-day` on the free fallback, so every live chat reply comes from
the template. The fallback works exactly as designed — six live requests
returned complete, correct replies and the endpoint never failed — but it
means any claim about *what the model writes* cannot be verified by running
it. Specifically, the chat formatting added in this phase is proved by
`tests/test_formatting.py`, by `test_a_model_draft_full_of_bad_markers_is_
cleaned_before_it_is_sent`, and by the renderer's own tests; it is **not**
confirmed that the live model takes up the `**bold**` the chat prompt now
permits. Re-run `backend/eval/` once the account has credit to settle that.

**What was spending it, found 18 December 2026.** The account's free tier
allows 50 model requests a day; `GET /api/v1/key` reports `is_free_tier: true`
and the account has never bought credit, so paid models answer 402 and every
`:free` model answers `free-models-per-day`. The backend itself was the main
consumer: its startup re-triage sent the same ~60 rule-abstained tickets to the
model on every boot, 60 to 64 calls per start across 23 measured starts. On a
host that sleeps when idle, every wake is a boot, so the allowance would be gone
before any customer arrived. Startup is now rules-only
(`LLM_CLASSIFY_ON_STARTUP=false`): a real start now reports `over 0 call(s)`,
with identical triage counts. The allowance now goes to customers.

**To restore live replies:** either wait for the daily reset (00:00 UTC), which
gives 50 requests, or add $10 of credit on OpenRouter, which unlocks 1,000 free
requests a day and the paid models.

---

## 6. There is no deployed backend, so the live site cannot answer

**Wanted by LOG-002 Phase 1:** the deployed frontend reaches the backend
through a documented path.

**Measured, 17 December 2026:**

```text
$ curl -s -o /dev/null -w "%{http_code}" -X POST \
    https://logisticsops-ai.netlify.app/api/chat --data '{"message":"x"}'
404
```

Two causes, and only one was fixable here. Nothing routed `/api/*` anywhere
— `netlify.toml` had no redirect rules at all — and there is no backend
deployed for a route to reach. Creating one needs an account this repository
cannot create, and the ticket is explicit that deployment is the user's step.

**Built instead (LOG-002 Phase 1):** the route. `scripts/netlify-build.sh` is
now the Netlify build command and writes `dist/_redirects` with a same-origin
proxy to `BACKEND_ORIGIN`, placed ahead of the SPA fallback. CI builds it with
and without a backend and checks the rule order. With `BACKEND_ORIGIN` unset,
the site behaves exactly as now — honestly unreachable — rather than proxying
to a guess.

**What is verified and what is not:** the build script's output is verified
locally and in CI. That Netlify serves those rules, and that a real request
crosses from the public site to a real backend, is **not** — it cannot be,
until a backend exists.

**To unblock:** deploy the backend per `DEPLOYMENT.md` §1, set
`BACKEND_ORIGIN` in Netlify per §2, redeploy, and run the `curl` in §2.

---

## 7. A decision only the owner can make: is the public site a demo or production?

**Why it matters now:** LOG-002 adds `APP_MODE`. In `production` — the
default, and what `render.yaml` sets — stub order data is refused, and from
Phase 2 on an order question with no real order system configured gets an
honest "integration not configured". In `demo`, stub data is allowed and every
response labels it.

There is no real order system. So a production backend behind the public site
will truthfully answer general questions and decline every order lookup; a
demo backend will answer order lookups from labelled sample data. Both are
honest. They are different products.

**Default chosen:** `production`, because the ticket defaults to it and a
demo setting left on by accident is the more dangerous mistake. Change
`APP_MODE` on the Render service to switch; no code changes either way.

---

## 8. Customer OTP needs an email provider

**Wanted by LOG-002 Phase 2:** email OTP as the default customer verification.

**Blocker:** no email provider is configured, and sending a one-time code
needs one. A code that is generated but never delivered verifies nothing.

**Plan:** build OTP against a provider interface, test it in
`CUSTOMER_AUTH_MODE=demo` (refused in production by `validate_runtime()`, which
is already enforced), and leave `otp` as the production default — under which
protected order data stays unreachable until a provider is configured. Not
started; this is Phase 2's work.

---

## 9. The risk rules miss common ways of describing an injury

**Found 18 December 2026, while testing that an escalation is never
downgraded.** Not a blocker in the external-dependency sense — it is a gap in
`classify.py`, recorded here so it is not lost before it is fixed.

| message | flagged "safety or injury"? |
|---|---|
| "the box exploded and I was **hurt**" | yes — critical |
| "I was **injured** by the package" | **no** |
| "caught fire and **burned** my hand" | **no** |
| "my child was **cut** by broken glass in the box" | **no**, and classed as ordinary damaged goods |

The last row is the dangerous one: a child's injury read as routine damage can
be routed for an automatic reply. Widening the patterns is the fix, but those
patterns also drive the classifier accuracy CI gates on (0.80 / 0.91), so it
needs its own change with the evaluation re-run — "cut" and "burn" have
innocent senses ("cut off", "price cut") that must not escalate every message.
