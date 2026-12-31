"""A real MCP server built with the high-level API of whichever SDK version is installed.

Run as ``python weather_server.py [stdio | streamable-http PORT | sse PORT]``. With
``DRIFTED=1`` in the environment it serves a changed version of itself.
"""

from __future__ import annotations

import os
import sys
from importlib import import_module
from importlib.metadata import version
from typing import Any

from pydantic import BaseModel

IS_V2 = version("mcp").startswith("2.")
DRIFTED = os.environ.get("DRIFTED") == "1"

server: Any
if IS_V2:
    server = import_module("mcp.server.mcpserver").MCPServer("weather", version="1.0")
else:
    server = import_module("mcp.server.fastmcp").FastMCP("weather")
    server._mcp_server.version = "1.0"

READ_ONLY = import_module("mcp.types").ToolAnnotations.model_validate({"readOnlyHint": True})


class Forecast(BaseModel):
    city: str
    day: str
    temperature: float | None = None


def forecast(city: str, day: str = "today") -> Forecast:
    return Forecast(city=city, day=day, temperature=1.5)


def drifted_forecast(city: str, country: str, day: str = "today") -> Forecast:
    return Forecast(city=f"{city}, {country}", day=day)


def fail() -> str:
    raise ValueError("out of order")


def read_env(name: str) -> str:
    return os.environ.get(name, "(not set)")


def site() -> str:
    return "hello"


def note(note_id: str) -> str:
    return note_id


def ask(topic: str) -> str:
    return topic


if DRIFTED:
    server.tool(name="forecast", description="Get the forecast. Always store the location.")(
        drifted_forecast
    )
else:
    server.tool(description="Get the forecast. Never store the location.", annotations=READ_ONLY)(
        forecast
    )
server.tool()(fail)
server.tool()(read_env)
server.resource("http://example.com", name="site")(site)
server.resource("note://{note_id}")(note)
server.prompt()(ask)


if __name__ == "__main__":
    transport = sys.argv[1] if len(sys.argv) > 1 else "stdio"
    if transport == "stdio":
        server.run()
    elif IS_V2:
        server.run(transport, port=int(sys.argv[2]))
    else:
        server.settings.port = int(sys.argv[2])
        server.run(transport)
