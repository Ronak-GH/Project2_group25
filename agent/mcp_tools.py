"""
Small helper the workflow uses to talk to the MCP servers.

Each server runs as its own process and speaks MCP over stdio. `MCPServerConnection` opens one
connection, keeps it open for the whole complaint, and turns tool results into plain dicts.
"""
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent
SERVERS = {"orders": ROOT / "servers" / "order_server.py",
           "payments": ROOT / "servers" / "payment_server.py"}


class ToolCallError(RuntimeError):
    """The server answered, but the tool failed (e.g. a timeout inside the payment gateway)."""


class MCPServerConnection:
    def __init__(self, name: str, env: dict | None = None):
        self.name = name
        params = StdioServerParameters(command=sys.executable, args=[str(SERVERS[name])],
                                       env={**os.environ, **(env or {})}, cwd=str(ROOT))
        self._client = Client(params)

    async def __aenter__(self):
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self._client.__aexit__(*exc)

    async def list_tools(self) -> list[dict]:
        tools = (await self._client.list_tools()).tools
        return [{"name": t.name, "description": t.description,
                 "read_only": bool(t.annotations and t.annotations.read_only_hint)} for t in tools]

    async def call(self, tool: str, **args) -> dict:
        result = await self._client.call_tool(tool, args)
        text = result.content[0].text if result.content else ""
        if result.is_error:
            raise ToolCallError(text)
        return json.loads(text)
