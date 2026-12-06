from typing import List
import random
from datetime import datetime, timedelta
from .schemas import ComplaintTicket, IssueCategory


customer_names = [
    "Sarah Johnson", "Michael Chen", "Emily Rodriguez", "David Kim",
    "Jessica Patel", "James Wilson", "Amanda Lee", "Robert Taylor",
    "Jennifer Martinez", "Chris Anderson", "Lisa Garcia", "Thomas Brown"
]

complaint_templates = {
    IssueCategory.TRACKING_DELAY: [
        "My order #ORD{num} was supposed to arrive 3 days ago, tracking still says in transit. Where is it?",
        "Package showing delayed for 48 hours, tracking hasn't updated. Order value ${val}",
        "Haven't received my order yet, it was marked shipped last week. Very frustrated with the delay.",
        "Tracking hasn't moved since Monday - is my package lost? I paid for expedited shipping.",
        "Delivery is late, I need this item for an event this weekend. Order #ORD{num}"
    ],
    IssueCategory.MISSING_DELIVERY: [
        "Tracking says delivered but I never received anything. Order #ORD{num}",
        "Package marked delivered to front porch but there's nothing there. $120 order value.",
        "Carrier says they left it with neighbor but neighbor doesn't have it. Need help locating.",
        "My package is missing, delivery attempted notice says they tried but I was home all day.",
        "Shows delivered 2 days ago, no package, no knock, no photo proof. Very disappointed."
    ],
    IssueCategory.DAMAGED_GOODS: [
        "Item arrived completely broken, packaging was crushed. Order #ORD{num}",
        "Product is damaged - the box was torn open and contents are scratched. Value ${val}",
        "Received wrong item and the one I ordered is damaged. This is unacceptable.",
        "Package was soaking wet when delivered, everything inside is ruined. Need replacement.",
        "The item arrived with a huge crack down the side, looks like it was dropped by carrier."
    ],
    IssueCategory.ADDRESS_ISSUE: [
        "Package delivered to wrong address, it went to 123 Main St instead of my address.",
        "Delivery attempted to old address, I updated my address 2 weeks ago. Order #ORD{num}",
        "Driver left it at wrong drop off location, need to have it re-routed to correct address.",
        "Address on label is missing apartment number, carrier left it in building lobby.",
        "Delivery note says 'no access' but someone was home, wrong address issue."
    ],
    IssueCategory.BILLING: [
        "I was charged twice for the same order #ORD{num}, need a refund immediately.",
        "Subscription renewed without warning, I tried to cancel 3 days before renewal. $${val}",
        "Billing error - I was charged $89 for an order that should have been $45. Need correction.",
        "Credit card was charged but order never went through, where is my confirmation?",
        "Return was processed 2 weeks ago but refund still hasn't appeared on my statement."
    ]
}


def generate_seed_tickets(count: int = 2000) -> List[ComplaintTicket]:
    tickets = []
    categories = list(IssueCategory)
    weights = [0.30, 0.25, 0.20, 0.15, 0.10]

    for i in range(count):
        category = random.choices(categories, weights=weights, k=1)[0]
        name = random.choice(customer_names)
        email = f"{name.lower().replace(' ', '.')}{random.randint(1,99)}@example.com"
        order_num = random.randint(100000, 999999)
        value = round(random.uniform(15.0, 220.0), 2)
        template = random.choice(complaint_templates[category])
        raw_text = template.format(num=order_num, val=value)

        sentiment = round(random.uniform(0.2, 0.8), 2)
        severity = round(1.0 - sentiment, 2)

        ticket = ComplaintTicket(
            customer_name=name,
            customer_email=email,
            raw_text=raw_text,
            order_id=f"ORD{order_num}",
            order_value=value,
            category=category,
            sentiment_score=sentiment,
            severity_score=severity,
            created_at=datetime.utcnow() - timedelta(hours=random.randint(1, 72))
        )
        tickets.append(ticket)

    return tickets