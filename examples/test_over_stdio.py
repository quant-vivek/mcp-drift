"""Test an agent against a recorded MCP server, without the server, a network or an API key.

Needs pytest and mcp-understudy. Works with versions 1 and 2 of the `mcp` SDK.
"""

import asyncio
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

CONTRACT = Path(__file__).with_name("weather.drift.json")
MOCK = StdioServerParameters(command="mcp-understudy", args=["mock", "--strict", str(CONTRACT)])


async def packing_advice(weather: ClientSession, trip: dict[str, object]) -> str:
    """Stands in for your agent."""
    result = await weather.call_tool("get_forecast", trip)
    answer = result.model_dump(by_alias=True)  # Gives the same names in both versions of the SDK.
    if answer["isError"]:
        return f"No advice. {answer['content'][0]['text']}"
    coldest = min(day["low"] for day in answer["structuredContent"]["days"])
    return "Take a coat." if coldest < 5 else "No coat needed."


def advice_for(**trip: object) -> str:
    async def run() -> str:
        async with stdio_client(MOCK) as (read, write), ClientSession(read, write) as weather:
            await weather.initialize()
            return await packing_advice(weather, trip)

    return asyncio.run(run())


def test_cold_city() -> None:
    assert advice_for(city="London", days=2) == "Take a coat."


def test_unknown_city() -> None:
    assert advice_for(city="Atlantis") == "No advice. Unknown city: Atlantis"
