"""Test an agent that reaches its MCP server by URL. The mock is started once for all tests.

Needs pytest and mcp-understudy. Works with versions 1 and 2 of the `mcp` SDK.
"""

import asyncio
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

CONTRACT = Path(__file__).with_name("weather.drift.json")


@pytest.fixture(scope="session")
def weather_url() -> Iterator[str]:
    with socket.socket() as probe:  # Ask the system for a free port.
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = ["mcp-understudy", "mock", "--strict", str(CONTRACT)]
    mock = subprocess.Popen([*command, "--transport", "http", "--port", str(port)])
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                if mock.poll() is not None or time.monotonic() > deadline:
                    pytest.fail("the mock did not start")
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        mock.terminate()
        mock.wait(timeout=10)


async def count_alerts(url: str, country: str) -> int:
    """Stands in for your agent."""
    async with (
        streamable_http_client(url) as (read, write, *_),
        ClientSession(read, write) as weather,
    ):
        await weather.initialize()
        result = await weather.call_tool("get_alerts", {"country": country})
        answer = result.model_dump(by_alias=True)  # Same names in both versions of the SDK.
        return len(answer["structuredContent"]["alerts"])


def test_no_alerts(weather_url: str) -> None:
    assert asyncio.run(count_alerts(weather_url, "GB")) == 0
