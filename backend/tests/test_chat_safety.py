"""
Injuries reported through the chat are critical and reach a person.

In a file of its own so it merges independently of other changes to
test_chat.py. The rule it exercises is in classify.py; see test_classify.py
for both directions -- the phrasings that must be recognised, and the
innocent ones that must not.
"""

from __future__ import annotations

import pytest


def post(client, message: str, **extra):
    return client.post("/api/chat", json={"message": message, **extra})


@pytest.mark.parametrize("message", [
    "my child was cut by broken glass in the box",
    "I was injured by the package",
    "The parcel caught fire and burned my hand",
])
def test_an_injury_in_chat_is_critical_and_reaches_a_person(client, message):
    """The phrasings the risk rules used to miss, end to end through the chat."""
    body = post(client, message).json()
    assert body["risk_level"] == "critical"
    assert body["decision"] == "escalated"
