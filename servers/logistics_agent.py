"""
Logistics partner agent (A2A 1.0).

This is a SEPARATE AGENT, not a tool: it belongs to the courier company, runs as its own web
service, and publishes an Agent Card at /.well-known/agent-card.json that says who it is and
what it can do. Our refund agent discovers it from that card and asks it a question by sending
a message, which the partner handles as a TASK: submitted -> working -> completed, with the
answer attached as an artifact (structured data: delivery status + proof).

It only knows the courier's own data (data/shipments.json). It reports facts; judging whether
the proof is good enough under the refund policy stays with our agent.

Run:  python servers/logistics_agent.py        (serves http://127.0.0.1:9100)
"""
import json
import os
import re
from pathlib import Path

import uvicorn
from a2a.helpers import get_message_text, new_data_part, new_task_from_user_message, new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill, TaskState
from starlette.applications import Starlette

HOST, PORT = "127.0.0.1", int(os.environ.get("LOGISTICS_PORT", "9100"))
SHIPMENTS = Path(__file__).resolve().parent.parent / "data" / "shipments.json"


def lookup(tracking_id: str) -> dict:
    data = json.loads(SHIPMENTS.read_text(encoding="utf-8"))
    s = data.get(tracking_id.strip().upper())
    if s is None:
        return {"found": False, "tracking_id": tracking_id, "error": "Unknown tracking ID"}
    return {"found": True, "tracking_id": tracking_id.strip().upper(), **s}


class LogisticsAgentExecutor(AgentExecutor):
    """Handles one A2A task: 'what happened to this parcel?'"""

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        task = context.current_task or new_task_from_user_message(context.message)
        if not context.current_task:
            await event_queue.enqueue_event(task)                          # state: submitted
        updater = TaskUpdater(event_queue=event_queue, task_id=task.id, context_id=task.context_id)
        await updater.update_status(state=TaskState.TASK_STATE_WORKING,
                                    message=new_text_message("Checking courier records..."))

        text = get_message_text(context.message) or ""
        match = re.search(r"TRK-\d+", text.upper())
        if not match:
            await updater.update_status(state=TaskState.TASK_STATE_REJECTED,
                                        message=new_text_message("Please send a tracking ID like TRK-9001."))
            return
        report = lookup(match.group(0))
        await updater.add_artifact(parts=[new_data_part(report)], name="delivery_report")
        await updater.update_status(state=TaskState.TASK_STATE_COMPLETED,
                                    message=new_text_message(f"Delivery report for {match.group(0)} ready."))

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("Cancel is not supported.")


AGENT_CARD = AgentCard(
    name="SwiftShip Logistics Agent",
    description="Courier partner agent. Reports a parcel's delivery status, scan history and proof of "
                "delivery (photo, signature, GPS distance from the address).",
    version="1.0.0",
    default_input_modes=["text/plain"],
    default_output_modes=["application/json"],
    capabilities=AgentCapabilities(streaming=False),
    supported_interfaces=[AgentInterface(protocol_binding="JSONRPC", url=f"http://{HOST}:{PORT}",
                                         protocol_version="1.0")],
    skills=[AgentSkill(
        id="delivery_status",
        name="Delivery status and proof",
        description="Given a tracking ID, returns status (delivered / in_transit / lost), scan events, "
                    "expected date and proof of delivery.",
        input_modes=["text/plain"], output_modes=["application/json"],
        tags=["logistics", "delivery", "proof-of-delivery"],
        examples=["Delivery status for TRK-9009"],
    )],
)


def build_app() -> Starlette:
    handler = DefaultRequestHandler(agent_executor=LogisticsAgentExecutor(), task_store=InMemoryTaskStore(),
                                    agent_card=AGENT_CARD)
    return Starlette(routes=[*create_agent_card_routes(AGENT_CARD), *create_jsonrpc_routes(handler, "/")])


if __name__ == "__main__":
    uvicorn.run(build_app(), host=HOST, port=PORT, log_level="warning")
