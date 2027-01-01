"""
Day 2 demo: discover the logistics partner's Agent Card, then ask it about four parcels via A2A tasks.

    python demo_a2a.py
"""
import asyncio
import json

from agent.a2a_client import ask_logistics, ensure_logistics_agent, fetch_agent_card


async def main():
    proc = await ensure_logistics_agent()
    try:
        card = await fetch_agent_card()
        print("Agent Card (from /.well-known/agent-card.json):")
        print(f"  name: {card.name}\n  skill: {card.skills[0].name} - {card.skills[0].description}")
        print(f"  endpoint: {card.supported_interfaces[0].url} ({card.supported_interfaces[0].protocol_binding}, "
              f"A2A {card.supported_interfaces[0].protocol_version})")
        for trk, note in [("TRK-9009", "TC09 lost"), ("TRK-9010", "TC10 signed"), ("TRK-9011", "TC11 no proof"),
                          ("TRK-9012", "TC12 in transit")]:
            r = await ask_logistics(trk)
            rep = r["report"]
            print(f"\n{trk} ({note}): task {r['task_id'][:8]}… {r['task_state']}")
            print(f"  status={rep['status']}  eta={rep.get('eta')}  proof={json.dumps(rep.get('proof'))}")
    finally:
        if proc:
            proc.terminate()


if __name__ == "__main__":
    asyncio.run(main())
