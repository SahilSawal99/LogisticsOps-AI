# Blockers

Things LOG-001 asks for that cannot be finished in this repository, with what
was built instead. The ticket's rule is followed throughout: build the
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

---

## 6. Production deployment of the console is not done

**Wanted by Phase 1:** verify the production request flow actually reaches the
backend.

**Blocker:** there is no deployed backend. Netlify serves a static site; the
FastAPI app has no host. Creating one needs an account this repository cannot
create.

**Built instead:** `render.yaml` and `DEPLOYMENT.md` describe the deployment
exactly, and the production flow is verified locally end to end against the
containerised stack. That is not the same as verifying it in production, and
this document says so rather than the final report implying otherwise.

**To unblock:** create the Render service, then follow `DEPLOYMENT.md`.
