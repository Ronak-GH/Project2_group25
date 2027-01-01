"""
How our refund agent talks to the logistics partner's agent over A2A.

1. DISCOVER: fetch the partner's Agent Card from /.well-known/agent-card.json
2. ASK:      send a message; the partner runs it as a TASK (submitted -> working -> completed)
3. READ:     take the structured 'delivery_report' artifact from the finished task
"""
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import httpx
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_data_parts, new_text_message
from a2a.types import Role, SendMessageRequest, TaskState

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = f"http://127.0.0.1:{os.environ.get('LOGISTICS_PORT', '9100')}"


async def fetch_agent_card(base_url: str = BASE_URL):
    async with httpx.AsyncClient(timeout=5) as http:
        return await A2ACardResolver(httpx_client=http, base_url=base_url).get_agent_card()


async def ensure_logistics_agent(base_url: str = BASE_URL) -> subprocess.Popen | None:
    """Start the partner agent in the background if it isn't running (handy for demos and tests)."""
    try:
        await fetch_agent_card(base_url)
        return None
    except Exception:
        proc = subprocess.Popen([sys.executable, str(ROOT / "servers" / "logistics_agent.py")],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(40):
            await asyncio.sleep(0.25)
            try:
                await fetch_agent_card(base_url)
                return proc
            except Exception:
                continue
        proc.terminate()
        raise RuntimeError("Logistics agent did not start")


async def ask_logistics(tracking_id: str, base_url: str = BASE_URL) -> dict:
    """Send one A2A task to the logistics agent and return its delivery report."""
    card = await fetch_agent_card(base_url)
    client = await create_client(agent=card, client_config=ClientConfig(streaming=False))
    try:
        request = SendMessageRequest(message=new_text_message(f"Delivery status for {tracking_id}", role=Role.ROLE_USER))
        async for chunk in client.send_message(request):
            task = chunk.task
            state = TaskState.Name(task.status.state)
            report = next((get_data_parts(a.parts)[0] for a in task.artifacts if a.name == "delivery_report"), None)
            return {"agent": card.name, "task_id": task.id, "task_state": state, "report": report}
    finally:
        await client.close()
    return {"agent": card.name, "task_state": "NO_RESPONSE", "report": None}
