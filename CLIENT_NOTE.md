# Your 2,000 complaints: what we found and what we built

**To:** Operations lead
**Date:** 11 December 2026
**In one line:** About a third of the inbox can be answered without a person, the rest
can't — and the reason is your data, not your customers.

---

## 1. The inbox is smaller than it looks

2,000 messages are not 2,000 problems.

| | Messages | What it means |
|---|---|---|
| Not complaints at all | **92** | Thank-yous, spam, out-of-office replies, wrong-number enquiries |
| Repeat contacts | **64** | The same customer chasing an issue they'd already reported |
| Empty messages | **58** | The row exists; the message body is blank |
| **Distinct, actionable complaints** | **~1,790** | |

The 64 repeat contacts matter more than their number suggests. People don't chase
a company that answered them. Every one is a complaint that went unanswered long
enough for the customer to write again.

## 2. What they're actually complaining about

| Problem | Share | Money at stake\* |
|---|---|---|
| Late delivery / tracking stopped updating | 27% | $53,300 |
| Marked delivered, never arrived | 20% | $42,700 |
| Arrived damaged | 17% | $32,100 |
| Billing — double charges, refunds owed | 14% | $33,100 |
| Wrong or incomplete address | 9% | $18,500 |
| Couldn't be classified confidently | 9% | $20,500 |

\* Only counting orders whose value we could read. See section 3 — that's 42% of
them, so **the real exposure is materially higher than these figures.**

Two things worth your attention:

- **Late delivery and "never arrived" are 47% of the inbox between them.** These
  are the same root cause seen from two angles: parcels going missing in the
  carrier leg. That's one operational problem, not two support categories.
- **Damaged goods is 17%, and 26 of those messages mention injury** — cut hands
  from broken glass, mostly. Those are a liability matter, not a refund matter.

## 3. The real problem is your data

This is the finding that constrains everything else.

| Defect | Rows | Share |
|---|---|---|
| No readable order value | 1,169 | **58%** |
| No order reference anywhere | 623 | **31%** |
| Unreadable or missing timestamp | 315 | 16% |
| Malformed email address | 110 | 6% |
| Missing customer name | 108 | 5% |
| Not in English | 65 | 3% |

**31% of complaints cannot be matched to an order.** Not by us, and not by your
team either — the order number simply isn't in the message or in the export's
order column. Someone has to write back and ask, which adds a day before any
work starts.

**58% have no readable order value.** Your export's `order_value` column is
populated for fewer than half the rows, and the rest only mention an amount in
passing, in six different notations (`$120`, `120 USD`, `£95`, `EUR 120.44`,
`209 dollars`, bare `120.44`). We parse all six. We still can't invent a number
that isn't there.

That single gap is what caps automation. An agent can't decide whether a refund
is within your approval limit when it can't tell what the order was worth.

**The highest-value fix available to you is not in the agent. It's putting the
order reference and order value into every complaint at the point of capture** —
a required field on the web form, and pulling them from the account for
logged-in customers.

We measured this rather than guessing. Re-running the same pipeline with an
order reference and value present on every row:

| Auto-approval limit | Today | With the capture fix |
|---|---|---|
| **$50** (current) | 33.6% | **50.0%** |
| $100 | 34.4% | 52.9% |
| $150 | 35.4% | 56.9% |
| $250 | 37.4% | 63.6% |

Read the two columns, not just the numbers. **Raising the limit on its own buys
you almost nothing** — 33.6% to 37.4% even at five times the limit — because the
blocker isn't the threshold, it's that we can't read the amount. Fix capture
first and the same dial becomes worth 14 points.

## 4. What we built

A triage service that reads your export and, for every complaint:

1. **Normalises it** — repairs the seven order-reference formats, six date
   formats, six currency notations, HTML entities, mojibake from a
   double-encoded export, quoted reply chains and mail signatures. Each defect
   is recorded against the ticket rather than silently patched.
2. **Classifies it** and says how confident it is.
3. **Scores severity** from explicit signals — injury, legal threats, churn
   threats, repeat contact, a deadline like a wedding.
4. **Looks up the order and the applicable policy.**
5. **Decides who handles it**, and states the reason in one plain sentence.
6. **Drafts the reply**, where a reply can be drafted.

**Results on your 2,000 rows** (the whole file, in 0.26 seconds):

| Outcome | Tickets | Share |
|---|---|---|
| Answered automatically | **672** | 33.6% |
| Draft ready, needs your approval | 954 | 47.7% |
| Escalated to a person | 282 | 14.1% |
| Closed, no action needed | 92 | 4.6% |

**Why the other 66% still needs a person**, in order of size:

| Tickets | Reason |
|---|---|
| 406 | The reply offers a remedy but the amount at stake is unknown |
| 295 | No order reference, so the reply can only ask for one |
| 254 | The remedy is worth more than the $50 auto-approval limit |
| 159 | The agent wasn't confident enough to classify it |
| 58 | The message is empty |
| 38 | The complaint isn't in English |
| 26 | The message mentions injury or a safety risk |

Read that list as a roadmap. The top two are data problems you can fix. The
third is a policy dial you can turn. Only the bottom four are genuinely jobs
for a human.

## 5. How well it works — measured, not asserted

Scored against 400 labelled complaints the classifier had never seen:

- **It commits to an answer on 93% of complaints.** On the other 7% it says so
  and routes to a person, rather than guessing.
- **When it commits, it's right 97.6% of the time.**
- **Its confidence is meaningful.** Where it reports high confidence, it is
  right 100% of the time in our sample; where it reports low confidence, about
  57%. That's the property that makes the abstentions trustworthy.

Weakest category is address issues, at 80% recall — those get confused with
"never arrived", because a parcel delivered to the wrong house is honestly both.

## 6. What we deliberately did not do

Stated plainly, because these are the things that would bite you later.

- **Nothing is sent to any customer.** No mail provider is connected. Approving
  a draft records the decision; it does not email anyone. Wiring up your mail
  provider is a small, deliberate next step.
- **Order lookups are stubbed.** Your order system isn't connected, so every
  lookup returns placeholder data clearly tagged `source: "stub"`, shown as
  such in the dashboard. No reply we draft asserts a delivery status we
  actually verified. One adapter class is the only thing to replace.
- **The policy text is placeholder.** We wrote five plausible clauses. Replace
  them with your real handbook; the citation mechanism already works.
- **Tickets live in memory.** Fine for a demo over 2,000 rows; wrong for
  production. Restarting loses approval decisions, and running more than one
  worker would give different workers different state. One module to swap for
  your database.
- **We ran on generated data.** You described the export but we were never sent
  it, so we built a 2,000-row file that reproduces the mess you described —
  including defects at the rates above. **Every number in this note comes from
  that file, not from your customers.** Point the service at your real export
  (one setting) and the same pipeline runs; expect the accuracy figures to move,
  and the data-quality figures to be the first thing worth re-reading. The
  capture-fix projection in section 3 also assumes your missing order values
  look like your present ones; if the orders with no recorded value are
  systematically larger, that 50% is optimistic.
- **We did not translate.** 65 non-English complaints are routed to a person
  rather than machine-translated into a reply we can't check.

## 7. What we'd do next, in order

1. **Make order reference and value required at capture.** Biggest automation
   win available, and it's not an AI change. Measured at 33.6% → 50.0%.
2. **Connect the order system.** Turns a drafted acknowledgement into a real
   answer about where the parcel is.
3. **Look at the carrier leg.** 47% of complaints are parcels late or lost in
   transit. That's an operations finding, not a support one.
4. **Then, and only then, revisit the $50 limit.** Worth 4 points today and 14
   points after the capture fix — so it's the last lever to pull, not the first.

---

### One thing to be careful about

The auto-approval limit gates on **what a reply commits**, not what the order
cost. A reply that says "we're chasing the carrier and will update you in 24
hours" commits no money, so it goes out regardless of order value. A reply that
offers a refund or replacement is gated on the amount.

This is why 34% automates rather than 2%. It also means **if someone edits a
reply template to promise a refund, the gate must be updated in the same
change** — there's a test that fails if they diverge, but it's worth knowing
about before anyone edits the templates.
