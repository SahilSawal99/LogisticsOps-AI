"""
Measure the triage pipeline against the labelled holdout.

Run:  python -m eval.evaluate

The numbers that matter here are deliberately split three ways, because a single
"accuracy" figure would hide the behaviour the client actually cares about:

  coverage          how often the agent commits to a category at all
  precision@commit  when it does commit, how often it is right
  recall by category which problems it systematically misses

An abstention (UNCLASSIFIED) is not scored as a wrong answer. It is the agent
routing a ticket to a human because it is not sure, which is the behaviour we
want on the hard cases -- but it is counted and reported, because an agent that
abstains on everything is useless no matter how precise it is.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from app.classify import classify
from app.config import get_settings
from app.ingest import load_tickets
from app.schemas import IssueCategory

EVAL_DIR = Path(__file__).resolve().parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--labels", default=str(EVAL_DIR / "holdout_labels.json"))
    ap.add_argument("--data", default=None,
                    help="complaint CSV to score against; defaults to the configured export")
    ap.add_argument("--json-out", default=str(EVAL_DIR / "results.json"))
    ap.add_argument("--check-coverage", type=float, default=None,
                    help="exit non-zero if coverage falls below this (for CI)")
    ap.add_argument("--check-precision", type=float, default=None,
                    help="exit non-zero if precision@commit falls below this (for CI)")
    args = ap.parse_args()

    settings = get_settings()
    csv_path = Path(args.data) if args.data else settings.complaints_csv
    tickets = {t.id: t for t in load_tickets(csv_path)}
    labels = json.loads(Path(args.labels).read_text())

    committed = 0
    correct = 0
    abstained = 0
    secondary_rescued = 0
    per_cat_tp: Counter[str] = Counter()
    per_cat_fp: Counter[str] = Counter()
    per_cat_support: Counter[str] = Counter()
    confusion: dict[str, Counter[str]] = defaultdict(Counter)
    abstain_reasons: Counter[str] = Counter()
    confidence_buckets: dict[str, list[bool]] = defaultdict(list)

    missing = 0
    for label in labels:
        ticket = tickets.get(label["complaint_id"])
        if ticket is None:
            missing += 1
            continue

        truth = label["primary"]
        per_cat_support[truth] += 1

        result = classify(
            ticket.text,
            subject=ticket.subject,
            min_confidence=settings.min_classification_confidence,
        )
        predicted = result.category.value

        if result.category == IssueCategory.UNCLASSIFIED:
            abstained += 1
            if not ticket.text:
                abstain_reasons["empty body"] += 1
            elif ticket.language not in ("en", "unknown"):
                abstain_reasons["non-English"] += 1
            elif result.confidence == 0.0:
                abstain_reasons["no signal matched"] += 1
            else:
                abstain_reasons["ambiguous, two categories tied"] += 1
            # Did the rules' kept hint point at the right answer anyway?
            if result.secondary and result.secondary[0].value == truth:
                secondary_rescued += 1
            confusion[truth]["(abstained)"] += 1
            continue

        committed += 1
        confusion[truth][predicted] += 1
        is_right = predicted == truth
        # A multi-issue message is scored right if the agent found either issue.
        if not is_right and predicted in label["labels"]:
            is_right = True

        bucket = (
            "high (>=0.8)" if result.confidence >= 0.8
            else "medium (0.5-0.8)" if result.confidence >= 0.5
            else "low (<0.5)"
        )
        confidence_buckets[bucket].append(is_right)

        if is_right:
            correct += 1
            per_cat_tp[truth] += 1
        else:
            per_cat_fp[predicted] += 1

    scored = committed + abstained
    if not scored:
        print("No labelled rows matched the export. Regenerate the data first.")
        return 1

    print("=" * 68)
    print(f"TRIAGE EVALUATION  --  {scored} labelled tickets")
    print("=" * 68)
    print(f"coverage           {committed / scored:6.1%}  ({committed} committed, {abstained} abstained)")
    print(f"precision@commit   {correct / committed:6.1%}  ({correct}/{committed} correct when it answered)")
    print(f"end-to-end correct {correct / scored:6.1%}  (counting every abstention as not-answered)")
    if abstained:
        print(f"of the {abstained} abstentions, {secondary_rescued} carried the right category as a hint for the human")
    if missing:
        print(f"note: {missing} labelled ids were not found in the export")

    print("\nper category")
    print(f"  {'category':<20} {'support':>7} {'recall':>8} {'precision':>10}")
    for cat in sorted(per_cat_support, key=lambda c: -per_cat_support[c]):
        support = per_cat_support[cat]
        tp = per_cat_tp[cat]
        recall = tp / support if support else 0.0
        predicted_total = tp + per_cat_fp[cat]
        precision = tp / predicted_total if predicted_total else 0.0
        print(f"  {cat:<20} {support:>7} {recall:>7.1%} {precision:>9.1%}")

    print("\nwhy it abstained")
    for reason, count in abstain_reasons.most_common():
        print(f"  {reason:<34} {count:>4}")

    print("\nis confidence meaningful? (accuracy within each band)")
    for bucket in ("high (>=0.8)", "medium (0.5-0.8)", "low (<0.5)"):
        results = confidence_buckets.get(bucket, [])
        if results:
            print(f"  {bucket:<20} {sum(results) / len(results):6.1%}  (n={len(results)})")

    print("\nconfusion (true -> predicted), where it got things wrong")
    for truth in sorted(confusion):
        wrong = {k: v for k, v in confusion[truth].items() if k != truth}
        if wrong:
            detail = ", ".join(f"{k} x{v}" for k, v in sorted(wrong.items(), key=lambda kv: -kv[1]))
            print(f"  {truth:<20} -> {detail}")

    payload = {
        "scored": scored,
        "committed": committed,
        "abstained": abstained,
        "coverage": committed / scored,
        "precision_at_commit": correct / committed if committed else 0.0,
        "end_to_end_correct": correct / scored,
        "per_category": {
            cat: {
                "support": per_cat_support[cat],
                "recall": per_cat_tp[cat] / per_cat_support[cat] if per_cat_support[cat] else 0.0,
                "precision": (
                    per_cat_tp[cat] / (per_cat_tp[cat] + per_cat_fp[cat])
                    if (per_cat_tp[cat] + per_cat_fp[cat]) else 0.0
                ),
            }
            for cat in per_cat_support
        },
        "abstain_reasons": dict(abstain_reasons),
    }
    Path(args.json_out).write_text(json.dumps(payload, indent=2))
    print(f"\nwrote {args.json_out}")

    # Quality gate. A classifier is easy to regress silently -- one over-broad
    # pattern and precision drops while every unit test still passes -- so CI
    # holds these two numbers to the measured baseline.
    failures: list[str] = []
    coverage = committed / scored
    precision = correct / committed if committed else 0.0
    if args.check_coverage is not None and coverage < args.check_coverage:
        failures.append(
            f"coverage {coverage:.3f} is below the required {args.check_coverage:.3f}"
        )
    if args.check_precision is not None and precision < args.check_precision:
        failures.append(
            f"precision@commit {precision:.3f} is below the required "
            f"{args.check_precision:.3f}"
        )
    if failures:
        print("\nQUALITY GATE FAILED")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    if args.check_coverage is not None or args.check_precision is not None:
        print("quality gate passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
