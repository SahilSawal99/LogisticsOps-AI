from typing import Dict, Any, Optional
from datetime import datetime, timedelta
import re
import random
from .schemas import IssueCategory


class OrderTools:
    @staticmethod
    async def get_order_status(order_id: str) -> Dict[str, Any]:
        await asyncio.sleep(0.3)
        statuses = ["in_transit", "out_for_delivery", "delayed", "delivered"]
        return {
            "order_id": order_id,
            "status": random.choice(statuses),
            "estimated_delivery": (datetime.utcnow() + timedelta(days=random.randint(1, 5))).isoformat(),
            "tracking_updates": [
                {"location": "Distribution Center", "timestamp": (datetime.utcnow() - timedelta(days=2)).isoformat()},
                {"location": "Local Hub", "timestamp": (datetime.utcnow() - timedelta(hours=6)).isoformat()}
            ],
            "carrier": random.choice(["FedEx", "UPS", "USPS", "DHL"]),
            "order_value": round(random.uniform(25.0, 250.0), 2)
        }

    @staticmethod
    async def search_policy_docs(query: str, category: Optional[str] = None) -> Dict[str, Any]:
        await asyncio.sleep(0.25)
        policies = {
            "refund": "Refunds are automatically processed for orders > $50 delayed by > 3 business days. For damaged goods, photo evidence required for claims over $100.",
            "delivery": "Standard delivery SLA is 3-5 business days. Expedited shipping is 1-2 days. Missing delivery reports require 24-hour waiting period for carrier trace.",
            "damaged": "Damaged goods claims must be filed within 7 days of delivery. Provide photos of packaging and product for fastest resolution.",
            "address": "Address correction requests can be processed up to 24 hours before delivery attempt. A $3.99 address correction fee may apply.",
            "billing": "Billing disputes must be submitted within 60 days of charge. All subscription cancellations require 48-hour notice before renewal."
        }
        relevant = [v for k, v in policies.items() if query.lower() in k or category == k]
        return {
            "query": query,
            "found_count": len(relevant) if relevant else len(policies),
            "results": relevant if relevant else list(policies.values()),
            "confidence": 0.87 if relevant else 0.65
        }

    @staticmethod
    async def draft_customer_reply(ticket_id: str, category: str, context: Dict[str, Any]) -> Dict[str, Any]:
        await asyncio.sleep(0.4)
        templates = {
            "tracking_delay": "Hi {name},\n\nThank you for reaching out about order #{order_id}. I've checked the tracking details and see your package is currently experiencing a brief delay. The carrier has updated us that delivery is now expected by {eta}.\n\nI've applied a $5.00 shipping credit to your account as an apology for the inconvenience.\n\nBest regards,\nCustomer Support",
            "missing_delivery": "Hi {name},\n\nI'm sorry to hear your package shows as delivered but hasn't arrived. I've initiated a trace request with the carrier, which typically takes 24-48 hours. In the meantime, I can resend your order at no additional cost or process a full refund - just let me know your preference.\n\nBest regards,\nCustomer Support",
            "damaged_goods": "Hi {name},\n\nThank you for reporting the damaged item. I'm very sorry this arrived in such condition. I've already initiated a replacement shipment that will go out today, and you should receive it within 2 business days. No return is necessary - you may keep the damaged item.\n\nBest regards,\nCustomer Support",
            "address_issue": "Hi {name},\n\nI understand there was an issue with the delivery address. I've corrected the shipping details in our system and notified the carrier of the updated delivery location. The next delivery attempt will go to the corrected address.\n\nBest regards,\nCustomer Support",
            "billing": "Hi {name},\n\nThank you for bringing this billing issue to our attention. I've reviewed your account and found the charge in question. I've processed a full refund of ${amount}, which should appear on your statement within 3-5 business days.\n\nBest regards,\nCustomer Support"
        }
        template = templates.get(category, templates["tracking_delay"])
        return {
            "ticket_id": ticket_id,
            "draft_subject": f"Update on your order #{context.get('order_id', 'XXX')}",
            "draft_body": template.format(**context),
            "tone": "professional_empathic",
            "auto_send_eligible": context.get("order_value", 0) < 50.0
        }

    @staticmethod
    async def request_human_approval(action_type: str, details: Dict[str, Any], threshold: float = 50.0) -> Dict[str, Any]:
        await asyncio.sleep(0.2)
        requires_approval = details.get("value", 0) > threshold or details.get("severity", 0) > 0.8
        return {
            "action_type": action_type,
            "requires_approval": requires_approval,
            "approval_reason": f"Value ${details.get('value', 0)} exceeds ${threshold} threshold" if requires_approval else "Within auto-approval limits",
            "approval_id": f"APP-{datetime.utcnow().strftime('%Y%m%d')}-{random.randint(1000, 9999)}",
            "can_proceed": not requires_approval
        }


class TicketClassifier:
    category_keywords = {
        IssueCategory.TRACKING_DELAY: ["tracking", "delay", "late", "stuck", "where is my", "haven't received", "pending", "in transit"],
        IssueCategory.MISSING_DELIVERY: ["never arrived", "missing", "not delivered", "shows delivered", "no package", "lost"],
        IssueCategory.DAMAGED_GOODS: ["broken", "damaged", "smashed", "crushed", "opened", "torn", "defective", "wrong item"],
        IssueCategory.ADDRESS_ISSUE: ["wrong address", "delivered to", "address incorrect", "wrong location", "drop off", "delivery location"],
        IssueCategory.BILLING: ["charge", "refund", "billing", "charged", "overcharged", "subscription", "payment", "invoice"]
    }

    @classmethod
    def classify(cls, text: str) -> tuple[IssueCategory, float, float]:
        text_lower = text.lower()
        scores = {}
        for cat, keywords in cls.category_keywords.items():
            scores[cat] = sum(1 for kw in keywords if kw in text_lower)
        if not scores or max(scores.values()) == 0:
            category = IssueCategory.OTHER
        else:
            category = max(scores.items(), key=lambda x: x[1])[0]
        severity = min(1.0, 0.3 + sum(1 for w in ["angry", "terrible", "awful", "horrible", "disappointed", "never again"] if w in text_lower) * 0.15)
        sentiment = 1.0 - severity
        return category, sentiment, severity

    @classmethod
    def extract_order_info(cls, text: str) -> Dict[str, Any]:
        order_match = re.search(r'order[ #:-]*([A-Z0-9]{6,12})', text, re.IGNORECASE)
        tracking_match = re.search(r'tracking[ #:-]*([A-Z0-9]{8,16})', text, re.IGNORECASE)
        value_match = re.search(r'\$(\d+\.?\d*)', text)
        return {
            "order_id": order_match.group(1) if order_match else None,
            "tracking_id": tracking_match.group(1) if tracking_match else None,
            "order_value": float(value_match.group(1)) if value_match else round(random.uniform(25.0, 150.0), 2)
        }


import asyncio