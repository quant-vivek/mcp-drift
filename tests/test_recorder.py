"""Recording a real server, over every transport."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any

import pytest

from helpers import MCP_UNDERSTUDY, RAW_SERVER_SCRIPT, SERVER_SCRIPT, contract
from mcp_understudy import _sdk, recorder
from mcp_understudy.differ import diff_contracts
from mcp_understudy.models import Contract, ToolCall, save_contract
from mcp_understudy.recorder import (
    HttpTarget,
    RecordError,
    StdioTarget,
    load_calls,
    record_contract,
)

if TYPE_CHECKING:
    from pathlib import Path

LOCAL = StdioTarget(sys.executable, (str(SERVER_SCRIPT),))
RAW = StdioTarget(sys.executable, (str(RAW_SERVER_SCRIPT),))

needs_v2 = pytest.mark.skipif(not _sdk.IS_V2, reason="version 1 only knows the handshake")


async def test_records_everything_the_server_declares() -> None:
    recorded = await record_contract(LOCAL)
    assert (recorded.server.name, recorded.server.version) == ("weather", "1.0")
    assert [tool.name for tool in recorded.tools] == ["fail", "forecast", "read_env"]
    forecast = recorded.tools[1]
    assert forecast.output_schema is not None
    assert forecast.effective_annotations.is_read_only
    assert [resource.name for resource in recorded.resources] == ["site"]
    assert [item.uri_template for item in recorded.resource_templates] == ["note://{note_id}"]
    assert [prompt.name for prompt in recorded.prompts] == ["ask"]
    assert recorded.samples == []


async def test_records_resource_uris_exactly_as_declared(tmp_path: Path) -> None:
    # The client of SDK version 1 would turn this into "http://example.com/".
    declared = contract(resources=[{"uri": "http://example.com", "name": "site"}])
    path = tmp_path / "contract.json"
    save_contract(declared, path)
    recorded = await record_contract(StdioTarget(MCP_UNDERSTUDY, ("mock", str(path))))
    assert recorded.resources == declared.resources


async def test_records_sample_calls_including_failures() -> None:
    calls = [ToolCall(tool="forecast", arguments={"city": "Zürich"}), ToolCall(tool="fail")]
    forecast, failure = (await record_contract(LOCAL, calls=calls)).samples
    assert forecast.response.structured_content == {
        "city": "Zürich",
        "day": "today",
        "temperature": 1.5,
    }
    assert not forecast.response.is_error
    assert failure.response.is_error


async def test_server_sees_only_the_environment_it_is_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOT_LISTED", "visible")
    target = StdioTarget(LOCAL.command, LOCAL.args, env={"LISTED": "visible"})
    calls = [ToolCall(tool="read_env", arguments={"name": n}) for n in ("NOT_LISTED", "LISTED")]
    samples = (await record_contract(target, calls=calls)).samples
    assert [item.response.content[0]["text"] for item in samples] == ["(not set)", "visible"]


async def test_http_and_sse_give_the_same_contract(
    http_server_url: str, sse_server_url: str
) -> None:
    baseline = await record_contract(LOCAL)
    for target in (HttpTarget(http_server_url), HttpTarget(sse_server_url, transport="sse")):
        changes = diff_contracts(baseline, await record_contract(target)).changes
        assert [change for change in changes if change.path != "protocolVersion"] == []


@pytest.mark.parametrize(
    ("target", "message"),
    [
        (StdioTarget("no-such-command"), "no-such-command"),
        (StdioTarget(sys.executable, ("-c", "pass")), "[Cc]onnection closed"),
        (StdioTarget(sys.executable, ("-c", "import time; time.sleep(30)")), "[Tt]imed out"),
        (HttpTarget("http://127.0.0.1:9/mcp"), "http://127.0.0.1:9/mcp"),
    ],
    ids=["missing", "exits", "silent", "refused"],
)
async def test_unreachable_servers(target: recorder.Target, message: str) -> None:
    with pytest.raises(RecordError, match=message):
        await record_contract(target, timeout=2)


async def test_calling_an_unknown_tool_is_an_error() -> None:
    with pytest.raises(RecordError, match="no tool named nope"):
        await record_contract(LOCAL, calls=[ToolCall(tool="nope")])


async def test_a_call_without_a_usable_answer_is_an_error_by_default() -> None:
    with pytest.raises(RecordError, match="calling refuse failed: this client cannot do that"):
        await record_contract(RAW, calls=[ToolCall(tool="refuse")])


async def test_a_call_without_a_usable_answer_can_be_left_out() -> None:
    failed: list[tuple[str, str]] = []
    recorded = await record_contract(
        RAW,
        calls=[ToolCall(tool=name) for name in ("refuse", "echo", "garble")],
        on_failed_call=lambda call, reason: failed.append((call.tool, reason)),
    )
    assert [sample.tool for sample in recorded.samples] == ["echo"]
    assert [name for name, _ in failed] == ["refuse", "garble"]
    assert failed[0][1] == "this client cannot do that"
    assert "unexpected answer" in failed[1][1]


async def test_a_server_that_goes_away_is_an_error_even_then() -> None:
    crash = StdioTarget(
        sys.executable,
        ("-c", RAW_SERVER_SCRIPT.read_text().replace("return _call(", "sys.exit(")),
    )
    with pytest.raises(RecordError, match="onnection closed"):
        await record_contract(
            crash, calls=[ToolCall(tool="echo")], on_failed_call=lambda *_: pytest.fail("called")
        )


def _tool_names(recorded: Contract) -> set[str]:
    return {tool.name for tool in recorded.tools} - {"echo", "refuse", "garble"}


@needs_v2
async def test_speaks_the_protocol_it_is_asked_to() -> None:
    newest = await record_contract(RAW)
    assert (newest.server.protocol_version, _tool_names(newest)) == ("2026-07-28", {"new_only"})
    # Any version that starts with a handshake stands for all of them.
    for version in ("2025-11-25", "2025-06-18"):
        older = await record_contract(RAW, protocol_version=version)
        assert (older.server.protocol_version, _tool_names(older)) == ("2025-06-18", {"old_only"})
    same = await record_contract(RAW, protocol_version="2026-07-28")
    assert same == newest


@needs_v2
async def test_uses_the_newest_protocol_if_the_server_gave_up_the_older_one() -> None:
    target = StdioTarget(RAW.command, RAW.args, env={"ONLY_NEW": "1"})
    recorded = await record_contract(target, protocol_version="2025-11-25")
    assert (recorded.server.protocol_version, _tool_names(recorded)) == ("2026-07-28", {"new_only"})


def test_targets_do_not_reveal_credentials() -> None:
    private = "do-not-show"
    remote = HttpTarget(f"https://user:{private}@host/mcp?q={private}", {"X-Auth": private})
    local = StdioTarget("npx", ("--auth", private), {"AUTH": private})
    assert str(remote) == "https://host/mcp"
    assert private not in f"{remote!r} {local}"


class _Pages:
    """Stands in for a connection that answers each request with the next page."""

    def __init__(self, *pages: dict[str, Any]) -> None:
        self._pages = list(pages)
        self.cursors: list[object] = []

    async def request(self, _method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        self.cursors.append((params or {}).get("cursor"))
        return self._pages.pop(0)


class _Unsupported(_Pages):
    async def request(self, _method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        raise _sdk.protocol_error(_sdk.METHOD_NOT_FOUND, f"Method not found ({params})")


async def _list_tools(pages: _Pages) -> list[Any]:
    connection: Any = pages
    return list(await recorder._list_all(connection, "tools/list", "tools"))


async def test_follows_pages() -> None:
    pages = _Pages({"tools": [{"name": "a"}], "nextCursor": "2"}, {"tools": [{"name": "b"}]})
    assert await _list_tools(pages) == [{"name": "a"}, {"name": "b"}]
    assert pages.cursors == [None, "2"]


async def test_gives_up_on_endless_pages() -> None:
    page = {"tools": [], "nextCursor": "again"}
    with pytest.raises(RecordError, match="never reaches its last page"):
        await _list_tools(_Pages(page, page, page))


async def test_rejects_a_listing_that_is_not_a_list() -> None:
    with pytest.raises(RecordError, match="did not return a list"):
        await _list_tools(_Pages({"tools": "none"}))


async def test_capability_without_its_method_counts_as_empty() -> None:
    assert await _list_tools(_Unsupported()) == []


def test_seed_files(tmp_path: Path) -> None:
    yaml_file, json_file = tmp_path / "seed.yaml", tmp_path / "seed.json"
    yaml_file.write_text("calls:\n  - tool: a\n    arguments: {day: 2026-01-15}\n  - tool: b\n")
    json_file.write_text('{\t"calls": [{"tool": "a", "arguments": {"day": "2026-01-15"}}]}')
    first, second = load_calls(yaml_file)
    assert first.arguments == {"day": "2026-01-15"}  # Not a date object, as YAML would have it.
    assert second.arguments == {}
    assert load_calls(json_file) == [first]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("calls: [", "cannot read seed file"),
        ("calls: []", "calls: List should have at least 1 item"),
        ("calls: [{tol: a}]", "calls.0.tol: Extra inputs are not permitted"),
        ("calls: [{tool: a}, {tool: a}]", "duplicate call"),
    ],
)
def test_invalid_seed_files(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "seed.yaml"
    path.write_text(text)
    with pytest.raises(RecordError) as caught:
        load_calls(path)
    assert message in str(caught.value)
