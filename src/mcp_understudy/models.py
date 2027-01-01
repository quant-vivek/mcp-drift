"""Pydantic models for the versioned ``mcp-understudy.json`` contract file.

This module deliberately does not import the ``mcp`` SDK: a contract means the same
thing whichever SDK version recorded it or reads it back.

Two kinds of model live here:

* Models of things the server declares (tools, resources, prompts). They type the fields
  mcp-understudy interprets and keep every other field verbatim, so fields added by later
  protocol revisions are recorded instead of being lost.
* Models of the contract file itself. They reject unknown fields, so a typo in a
  hand-edited file is an error rather than a silently ignored setting.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal, NoReturn, Self, TypeAlias

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic.alias_generators import to_camel

if TYPE_CHECKING:
    from collections.abc import Hashable, Iterable

FORMAT_VERSION: Final = 1
"""Contract format written by this release. Bumped only for incompatible changes."""

DEFAULT_CONTRACT_PATH: Final = Path("mcp-understudy.json")

JsonObject: TypeAlias = dict[str, JsonValue]

# Pydantic gives up on values that are nested a few hundred levels deep.
_MAX_DEPTH: Final = 100
_TOO_DEEP: Final = "not a contract: it is nested too deeply"


class ContractError(ValueError):
    """A contract file is missing, malformed or in an unsupported format."""


class _ServerDeclared(BaseModel):
    """Something the server declares: unknown fields are kept verbatim in ``model_extra``."""

    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="allow", frozen=True
    )

    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)


class _FileSection(BaseModel):
    """A part of the contract file format: unknown fields are rejected."""

    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid", frozen=True
    )


class ToolAnnotations(_ServerDeclared):
    """Behaviour hints on a tool.

    The ``*_hint`` fields hold what the server sent, where ``None`` means "not sent". The
    ``is_*`` properties apply the defaults from the MCP specification. Those defaults are
    pessimistic: a tool that says nothing is assumed to be destructive and open-world, so
    dropping ``destructiveHint: false`` is a safety downgrade even though no field became
    ``true``.
    """

    title: str | None = None
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None

    @property
    def is_read_only(self) -> bool:
        return self.read_only_hint is True

    @property
    def is_destructive(self) -> bool:
        """Always false for a read-only tool, where the hint has no meaning."""
        return not self.is_read_only and self.destructive_hint is not False

    @property
    def is_idempotent(self) -> bool:
        """Always true for a read-only tool, where the hint has no meaning."""
        return self.is_read_only or self.idempotent_hint is True

    @property
    def is_open_world(self) -> bool:
        return self.open_world_hint is not False


class ToolContract(_ServerDeclared):
    """A tool as declared by ``tools/list``."""

    name: str
    title: str | None = None
    description: str | None = None
    input_schema: JsonObject
    output_schema: JsonObject | None = None
    annotations: ToolAnnotations | None = None

    @property
    def effective_annotations(self) -> ToolAnnotations:
        """The tool's annotations, or an empty set (all defaults) when it declares none."""
        return self.annotations or ToolAnnotations()


class ResourceContract(_ServerDeclared):
    """A resource as declared by ``resources/list``, identified by its URI."""

    uri: str
    name: str
    title: str | None = None
    description: str | None = None
    mime_type: str | None = None


class ResourceTemplateContract(_ServerDeclared):
    """A parameterised resource as declared by ``resources/templates/list``."""

    uri_template: str
    name: str
    title: str | None = None
    description: str | None = None
    mime_type: str | None = None


class PromptArgument(_ServerDeclared):
    """An argument accepted by a prompt."""

    name: str
    title: str | None = None
    description: str | None = None
    required: bool | None = None

    @property
    def is_required(self) -> bool:
        return self.required is True


class PromptContract(_ServerDeclared):
    """A prompt as declared by ``prompts/list``."""

    name: str
    title: str | None = None
    description: str | None = None
    arguments: list[PromptArgument] | None = None


class ServerInfo(_FileSection):
    """Identity of the recorded server.

    The command line or URL used to reach it is deliberately not recorded: both often carry
    credentials, and contract files are meant to be committed.
    """

    name: str
    version: str
    title: str | None = None
    protocol_version: str | None = None
    instructions: str | None = None
    """Server-supplied text that clients may put in the model's prompt, so it can drift too."""


class ToolCall(_FileSection):
    """A deterministic ``tools/call`` request."""

    tool: str
    arguments: JsonObject = Field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        """Identity of the call: argument order and ``1`` versus ``1.0`` do not matter."""
        return self.tool, json.dumps(_normalise_numbers(self.arguments), sort_keys=True)


class SeedFile(_FileSection):
    """The calls ``mcp-understudy record`` should execute, loaded from a YAML or JSON seed file."""

    calls: list[ToolCall] = Field(min_length=1)

    @field_validator("calls")
    @classmethod
    def _reject_duplicate_calls(cls, calls: list[ToolCall]) -> list[ToolCall]:
        _require_unique("call", (call.key for call in calls))
        return calls


class ToolResponse(_FileSection):
    """The recorded result of a tool call."""

    content: list[JsonObject] = Field(default_factory=list)
    structured_content: JsonValue = None
    """``None`` means absent: the MCP SDK does not distinguish the two either."""
    is_error: bool = False
    meta: JsonObject | None = Field(default=None, alias="_meta")
    """Metadata of the server's own. Absent from files written before version 0.2.2."""


class SampleCall(ToolCall):
    """A tool call together with its golden response."""

    response: ToolResponse
    delay_seconds: float | None = Field(default=None, ge=0, allow_inf_nan=False, strict=True)
    """How long the mock waits before it answers. Never recorded, only added by hand."""


class Contract(_FileSection):
    """Everything a consumer relies on from one MCP server.

    Declarations are held sorted by identity, so a server that lists the same tools in a
    different order produces the same contract file.
    """

    format_version: Literal[1] = FORMAT_VERSION
    server: ServerInfo
    tools: list[ToolContract] = Field(default_factory=list)
    resources: list[ResourceContract] = Field(default_factory=list)
    resource_templates: list[ResourceTemplateContract] = Field(default_factory=list)
    prompts: list[PromptContract] = Field(default_factory=list)
    samples: list[SampleCall] = Field(default_factory=list)

    @field_validator("tools")
    @classmethod
    def _normalise_tools(cls, tools: list[ToolContract]) -> list[ToolContract]:
        _require_unique("tool", (tool.name for tool in tools))
        return sorted(tools, key=lambda tool: tool.name)

    @field_validator("resources")
    @classmethod
    def _normalise_resources(cls, resources: list[ResourceContract]) -> list[ResourceContract]:
        _require_unique("resource", (resource.uri for resource in resources))
        return sorted(resources, key=lambda resource: resource.uri)

    @field_validator("resource_templates")
    @classmethod
    def _normalise_resource_templates(
        cls, templates: list[ResourceTemplateContract]
    ) -> list[ResourceTemplateContract]:
        _require_unique("resource template", (template.uri_template for template in templates))
        return sorted(templates, key=lambda template: template.uri_template)

    @field_validator("prompts")
    @classmethod
    def _normalise_prompts(cls, prompts: list[PromptContract]) -> list[PromptContract]:
        _require_unique("prompt", (prompt.name for prompt in prompts))
        return sorted(prompts, key=lambda prompt: prompt.name)

    @model_validator(mode="after")
    def _check_samples(self) -> Self:
        _require_unique("sample call", (sample.key for sample in self.samples))
        unknown = {sample.tool for sample in self.samples} - {tool.name for tool in self.tools}
        if unknown:
            raise ValueError(f"samples call tools that are not in the contract: {sorted(unknown)}")
        return self

    @classmethod
    def from_json(cls, text: str) -> Self:
        """Parse a contract file's text, raising ``ContractError`` if it is not valid."""
        try:
            data = json.loads(text, parse_constant=_reject_constant)
        except ValueError as error:
            raise ContractError(f"not valid JSON: {error}") from error
        except RecursionError as error:
            raise ContractError(_TOO_DEEP) from error
        if not isinstance(data, dict):
            raise ContractError("not a contract: expected a JSON object")

        # Checked before validation so that a newer format gives one clear message rather
        # than a list of unrelated field errors.
        version = data.get("formatVersion")
        if version is None:
            raise ContractError("not a contract: 'formatVersion' is missing")
        if isinstance(version, bool) or version != FORMAT_VERSION:
            raise ContractError(
                f"unsupported formatVersion {version!r}: this release of mcp-understudy reads "
                f"version {FORMAT_VERSION}"
            )
        try:
            return cls.model_validate(data)
        except ValidationError as error:
            if _is_too_deep(error):
                raise ContractError(_TOO_DEEP) from error
            raise ContractError(f"invalid contract:\n{describe_validation_error(error)}") from error

    def to_json(self) -> str:
        """Serialise to the contract file format.

        Invisible characters (zero-width, bidirectional controls, Unicode tags) are written
        as ``\\u`` escapes. They are a common way to hide instructions in a tool description,
        and this makes them show up in code review. Visible non-English text stays readable.

        Raises:
            ContractError: The server sent a NaN or an infinity, which JSON does not have.
        """
        data = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        try:
            text = json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False)
        except ValueError as error:
            raise ContractError(
                f"{_find_unusual_number(data)} has a NaN or an infinity, which JSON does not have, "
                "so the contract cannot be saved"
            ) from error
        return escape_invisible(text) + "\n"


def load_contract(path: Path) -> Contract:
    """Read a contract file, raising ``ContractError`` with the path if it cannot be used."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ContractError(f"cannot read {path}: {error}") from error
    try:
        return Contract.from_json(text)
    except ContractError as error:
        raise ContractError(f"{path}: {error}") from error


def save_contract(contract: Contract, path: Path) -> None:
    """Write a contract file, creating parent directories as needed.

    Raises:
        ContractError: The server sent a NaN or an infinity, which JSON does not have.
    """
    text = contract.to_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _require_unique(kind: str, keys: Iterable[Hashable]) -> None:
    seen: set[Hashable] = set()
    for key in keys:
        if key in seen:
            raise ValueError(f"duplicate {kind}: {key!r}")
        seen.add(key)


def escape_invisible(text: str) -> str:
    """Write characters that do not show up when printed, except newlines, as escapes."""
    return "".join(
        char if char.isprintable() or char == "\n" else json.dumps(char)[1:-1] for char in text
    )


def _normalise_numbers(value: JsonValue) -> JsonValue:
    """Turn whole floats into integers. JSON has one number type, and clients differ."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, list):
        return [_normalise_numbers(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalise_numbers(item) for key, item in value.items()}
    return value


def _find_unusual_number(data: dict[str, list[JsonObject]]) -> str:
    """Name the part of a contract that has a number which JSON does not have."""
    for section, noun, key in (
        ("tools", "tool", "name"),
        ("resources", "resource", "uri"),
        ("resourceTemplates", "resource template", "uriTemplate"),
        ("prompts", "prompt", "name"),
        ("samples", "sample call to", "tool"),
    ):
        for item in data[section]:
            try:
                json.dumps(item, allow_nan=False)
            except ValueError:
                return f"{noun} {item[key]}"
    return "the server"


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not a JSON value")


def _is_too_deep(error: ValidationError) -> bool:
    problems = error.errors(include_url=False, include_input=False)
    return any(len(problem["loc"]) > _MAX_DEPTH for problem in problems)


def describe_validation_error(error: ValidationError) -> str:
    """List each problem with its location, one per line."""
    if _is_too_deep(error):
        return "  it is nested too deeply"  # The full location would fill the screen.
    return "\n".join(
        f"  {'.'.join(str(part) for part in problem['loc']) or '(contract)'}: {problem['msg']}"
        for problem in error.errors(include_url=False, include_input=False)
    )
