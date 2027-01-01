"""Give a LangGraph agent the tools of a recorded MCP server.

Needs mcp-understudy and langchain-mcp-adapters, which brings version 1 of the `mcp` SDK.
"""

import asyncio

from langchain_mcp_adapters.client import MultiServerMCPClient


async def main() -> None:
    client = MultiServerMCPClient(
        {
            "weather": {
                "transport": "stdio",
                "command": "mcp-understudy",
                "args": ["mock", "--strict", "weather.drift.json"],
            }
        }
    )
    tools = await client.get_tools()
    print([tool.name for tool in tools])
    alerts = next(tool for tool in tools if tool.name == "get_alerts")
    print(await alerts.ainvoke({"country": "GB"}))


asyncio.run(main())
