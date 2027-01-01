"""Record a live MCP server into a contract."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from importlib.metadata import version
from typing import TYPE_CHECKING, Any, Final, Literal, TypeAlias, TypeVar
from urllib.parse import urlsplit

import yaml
from pydantic import ValidationError

from mcp_understudy import _sdk
from mcp_understudy.models import (
    Contract,
    JsonObject,
    SampleCall,
    SeedFile,
    ServerInfo,
    ToolCall,
    ToolResponse,
    describe_validation_error,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
    from pathlib import Path

    from pydantic import JsonValue

DEFAULT_TIMEOUT: Final = 60.0
"""Seconds to wait for each answer. Starting a server with npx or uvx can mean a download."""

# A server that never stops handing out cursors would otherwise keep us here forever.
_MAX_PAGES: Final = 1000

_T = TypeVar("_T")


class RecordError(RuntimeError):
    """The server could not be reached, or did not behave like an MCP server."""


@dataclass(frozen=True, slots=True)
class CallFailure:
    """A call that got no usable result at all, not even one that reports an error."""

    message: str


ReplayOutcome: TypeAlias = ToolResponse | CallFailure | None
"""What a sample call gave this time. ``None`` if the server no longer has the tool."""


@dataclass(frozen=True, slots=True)
class StdioTarget:
    """A local server, started as a subprocess.

    The server does not inherit this process's environment, since it may be third-party code.
    Anything it needs beyond basics such as ``PATH`` and ``HOME`` has to be listed in ``env``.
    """

    command: str
    args: Sequence[str] = ()
    env: Mapping[str, str] = field(default_factory=dict, repr=False)
    cwd: str | None = None

    def __str__(self) -> str:
        """The command without its arguments, which may contain credentials."""
        return f"command {self.command!r}"


@dataclass(frozen=True, slots=True)
class HttpTarget:
    """A remote server."""

    url: str = field(repr=False)
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    transport: Literal["http", "sse"] = "http"

    def __str__(self) -> str:
        """The address without user info and query, which may contain credentials."""
        parts = urlsplit(self.url)
        return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}"


Target: TypeAlias = StdioTarget | HttpTarget


async def record_contract(
    target: Target,
    *,
    calls: Sequence[ToolCall] = (),
    timeout: float = DEFAULT_TIMEOUT,
    protocol_version: str | None = None,
    on_failed_call: Callable[[ToolCall, str], None] | None = None,
) -> Contract:
    """Snapshot what a server declares, and the responses to the given tool calls.

    The calls are really executed, in order. A call that the tool itself reports as failed is
    recorded like any other, because agents have to cope with those too.

    A server can offer other tools to clients of another MCP protocol version. To compare the
    result with an older contract, pass that contract's ``server.protocol_version``. It is used
    as far as the server and the installed SDK support it.

    A call that gets no usable answer at all, such as a protocol error, cannot be recorded. That
    is an error, unless ``on_failed_call`` is given: it then receives the call and the reason, and
    the call is left out.

    Raises:
        RecordError: The server could not be reached, broke the protocol, or has no tool with
            the name used in one of the calls.
    """
    return await _with_connection(
        target, timeout, protocol_version, lambda server: _record(server, calls, on_failed_call)
    )


async def replay_contract(
    target: Target, baseline: Contract, *, timeout: float = DEFAULT_TIMEOUT
) -> tuple[Contract, list[ReplayOutcome]]:
    """Snapshot what a server declares, and execute the sample calls of a contract again.

    The calls are really executed, in order. The outcomes are in the order of the samples. A call
    that fails does not stop the others.

    Raises:
        RecordError: The server could not be reached, went away, or broke the protocol in
            anything other than its answer to a call.
    """

    async def replay(connection: _sdk.Connection) -> tuple[Contract, list[ReplayOutcome]]:
        current = await _record(connection, ())
        tools = {tool.name for tool in current.tools}
        return current, await _replay(connection, baseline.samples, tools)

    return await _with_connection(target, timeout, baseline.server.protocol_version, replay)


async def _with_connection(
    target: Target,
    timeout: float,
    protocol_version: str | None,
    action: Callable[[_sdk.Connection], Awaitable[_T]],
) -> _T:
    """Connect, run the action, and turn whatever goes wrong into a ``RecordError``."""
    handshake_only = protocol_version is not None and _sdk.starts_with_handshake(protocol_version)
    is_connected = False
    try:
        async with _sdk.connect(
            _transport(target, timeout),
            timeout=timeout,
            client_version=version("mcp-understudy"),
            handshake_only=handshake_only,
        ) as connection:
            is_connected = True
            return await action(connection)
    except Exception as error:
        cause = _root_cause(error)
        if handshake_only and not is_connected and _sdk.is_handshake_refused(cause):
            # The server has dropped the older protocol since. Compare over what it speaks now.
            return await _with_connection(target, timeout, None, action)
        if isinstance(cause, RecordError):
            raise RecordError(f"cannot record {target}: {cause}") from error
        if isinstance(cause, ValidationError):
            detail = f"unexpected answer from the server:\n{describe_validation_error(cause)}"
        else:
            detail = str(cause) or type(cause).__name__
        raise RecordError(f"cannot record {target}: {detail}") from error


def load_calls(path: Path) -> list[ToolCall]:
    """Read the tool calls to execute from a YAML or JSON seed file."""
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text) if path.suffix == ".json" else yaml.load(text, _SeedLoader)  # noqa: S506
        return SeedFile.model_validate(data).calls
    except ValidationError as error:
        problems = describe_validation_error(error)
        raise RecordError(f"invalid seed file {path}:\n{problems}") from error
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise RecordError(f"cannot read seed file {path}: {error}") from error


class _SeedLoader(yaml.SafeLoader):
    """Safe YAML, except that dates stay strings, as they have to be in JSON arguments."""


_SeedLoader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def _transport(target: Target, timeout: float) -> _sdk.Transport:
    if isinstance(target, StdioTarget):
        return _sdk.stdio_transport(target.command, list(target.args), target.env, target.cwd)
    if target.transport == "sse":
        return _sdk.sse_transport(target.url, target.headers, timeout)
    return _sdk.http_transport(target.url, target.headers)


async def _record(
    connection: _sdk.Connection,
    calls: Sequence[ToolCall],
    on_failed_call: Callable[[ToolCall, str], None] | None = None,
) -> Contract:
    capabilities = connection.capabilities
    tools: list[JsonObject] = []
    resources: list[JsonObject] = []
    templates: list[JsonObject] = []
    prompts: list[JsonObject] = []
    if "tools" in capabilities:
        tools = await _list_all(connection, "tools/list", "tools")
    if "resources" in capabilities:
        resources = await _list_all(connection, "resources/list", "resources")
        templates = await _list_all(connection, "resources/templates/list", "resourceTemplates")
    if "prompts" in capabilities:
        prompts = await _list_all(connection, "prompts/list", "prompts")

    unknown = {call.tool for call in calls} - {str(tool.get("name")) for tool in tools}
    if unknown:
        raise RecordError(f"the server has no tool named {', '.join(sorted(unknown))}")
    samples: list[SampleCall] = []
    if calls:
        await connection.list_tools_for_calling()
        for call in calls:
            response = await _call(connection, call)
            if isinstance(response, ToolResponse):
                samples.append(
                    SampleCall(tool=call.tool, arguments=call.arguments, response=response)
                )
            elif on_failed_call is None:
                raise RecordError(f"calling {call.tool} failed: {response.message}")
            else:
                on_failed_call(call, response.message)

    info = connection.server_info
    contract: dict[str, Any] = {
        "server": ServerInfo(
            # From protocol 2026-07-28, servers may choose not to identify themselves.
            name=str(info.get("name", "unknown")),
            version=str(info.get("version", "unknown")),
            title=_optional_text(info.get("title")),
            protocol_version=connection.protocol_version,
            instructions=connection.instructions,
        ),
        "tools": tools,
        "resources": resources,
        "resource_templates": templates,
        "prompts": prompts,
        "samples": samples,
    }
    return Contract.model_validate(contract)


async def _list_all(connection: _sdk.Connection, method: str, key: str) -> list[JsonObject]:
    """Collect every page of a listing."""
    items: list[JsonObject] = []
    seen: set[str] = set()
    cursor: str | None = None
    while True:
        try:
            page = await connection.request(method, {"cursor": cursor} if cursor else None)
        except _sdk.ProtocolError as error:
            # Servers often advertise a capability without implementing all of its methods.
            if _sdk.error_code(error) == _sdk.METHOD_NOT_FOUND:
                return items
            raise RecordError(f"{method} failed: {error}") from error
        entries = page.get(key)
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            raise RecordError(f"{method} did not return a list of {key}")
        items.extend(entry for entry in entries if isinstance(entry, dict))

        cursor = _optional_text(page.get("nextCursor"))
        if not cursor:
            return items
        if cursor in seen or len(seen) >= _MAX_PAGES:
            raise RecordError(f"{method} never reaches its last page")
        seen.add(cursor)


async def _replay(
    connection: _sdk.Connection, samples: Sequence[SampleCall], tools: Collection[str]
) -> list[ReplayOutcome]:
    outcomes: list[ReplayOutcome] = []
    if any(sample.tool in tools for sample in samples):
        await connection.list_tools_for_calling()
    for sample in samples:
        outcomes.append(await _call(connection, sample) if sample.tool in tools else None)
    return outcomes


async def _call(connection: _sdk.Connection, call: ToolCall) -> ToolResponse | CallFailure:
    """Execute one tool call.

    Raises:
        RecordError: The server is gone, so that nothing more can be learned from it.
    """
    try:
        result = await connection.request(
            "tools/call", {"name": call.tool, "arguments": call.arguments}
        )
    except _sdk.ProtocolError as error:
        if _sdk.is_connection_closed(error):
            raise RecordError(f"calling {call.tool} failed: {error}") from error
        return CallFailure(str(error))
    if result.get("resultType", "complete") != "complete":
        return CallFailure(f"{call.tool} asked for user input, which a recording cannot give")
    try:
        return ToolResponse.model_validate(
            {
                "content": result.get("content", []),
                "structuredContent": result.get("structuredContent"),
                "isError": result.get("isError", False),
            }
        )
    except ValidationError as error:
        return CallFailure(f"unexpected answer:\n{describe_validation_error(error)}")


def _optional_text(value: JsonValue) -> str | None:
    return value if isinstance(value, str) else None


def _root_cause(error: BaseException) -> BaseException:
    """The error that matters, out of the nested groups that task groups raise."""
    if not isinstance(error, BaseExceptionGroup):
        return error
    causes = [_root_cause(nested) for nested in error.exceptions]
    return next((cause for cause in causes if isinstance(cause, RecordError)), causes[0])
