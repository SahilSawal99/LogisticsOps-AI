import pytest
from app.tools import TicketClassifier, OrderTools
from app.schemas import ComplaintTicket, IssueCategory


@pytest.mark.asyncio
async def test_ticket_classification():
    text = "My package shows delivered but I never received it, order #12345"
    category, sentiment, severity = TicketClassifier.classify(text)
    assert category == IssueCategory.MISSING_DELIVERY
    assert 0 <= sentiment <= 1
    assert 0 <= severity <= 1


@pytest.mark.asyncio
async def test_order_status_tool():
    result = await OrderTools.get_order_status("ORD12345")
    assert "order_id" in result
    assert "status" in result
    assert "carrier" in result


def test_order_info_extraction():
    text = "Order #ORD98765 tracking ABC12345 value $75.99"
    info = TicketClassifier.extract_order_info(text)
    assert info["order_id"] == "ORD98765"
    assert info["order_value"] > 0