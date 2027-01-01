"""A2A logistics agent: own Agent Card, answers through a task, reports delivery facts."""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent.a2a_client import ask_logistics, ensure_logistics_agent, fetch_agent_card  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def logistics_agent():
    proc = asyncio.run(ensure_logistics_agent())
    yield
    if proc:
        proc.terminate()


def test_agent_card_is_published():
    card = asyncio.run(fetch_agent_card())
    assert card.name == "SwiftShip Logistics Agent"
    assert card.skills[0].id == "delivery_status"
    assert card.supported_interfaces[0].protocol_version == "1.0"


def test_lost_parcel_reported_through_a_completed_task():
    r = asyncio.run(ask_logistics("TRK-9009"))
    assert r["task_state"] == "TASK_STATE_COMPLETED" and r["task_id"]
    assert r["report"]["status"] == "lost" and r["report"]["order_id"] == "ORD-5009"


def test_delivery_proof_is_returned():
    strong = asyncio.run(ask_logistics("TRK-9010"))["report"]["proof"]
    weak = asyncio.run(ask_logistics("TRK-9011"))["report"]["proof"]
    assert strong["signature"] and strong["photo"] and strong["gps_distance_m"] == 20
    assert not weak["signature"] and not weak["photo"] and weak["gps_distance_m"] == 900


def test_in_transit_has_expected_date():
    r = asyncio.run(ask_logistics("TRK-9012"))["report"]
    assert r["status"] == "in_transit" and r["eta"] == "2026-12-17"


def test_unknown_tracking_id():
    r = asyncio.run(ask_logistics("TRK-0000"))["report"]
    assert r["found"] is False
