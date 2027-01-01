"""The contract file format."""

from __future__ import annotations

import json
import math
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

from helpers import EXAMPLE, contract, tool
from mcp_understudy import Contract, ContractError, load_contract, save_contract
from mcp_understudy.models import ToolCall

if TYPE_CHECKING:
    from pathlib import Path

MINIMAL: dict[str, Any] = {"formatVersion": 1, "server": {"name": "s", "version": "1"}}


def test_example_is_exactly_what_we_would_write() -> None:
    assert load_contract(EXAMPLE).to_json() == EXAMPLE.read_text(encoding="utf-8")


def test_unknown_server_fields_and_nulls_in_schemas_survive() -> None:
    schema = {"type": "object", "properties": {"x": {"default": None, "enum": [None, "a"]}}}
    declared = tool(inputSchema=schema, _meta={"vendor": None}, icons=[{"src": "i.png"}])
    written = json.loads(contract(tools=[declared]).to_json())["tools"][0]
    assert written == declared


def test_metadata_of_a_response_is_optional() -> None:
    meta = {"vendor/cost": {"tokens": None}}
    for response in ({}, {"_meta": meta}):
        sample = {"tool": "t", "arguments": {}, "response": response}
        original = contract(tools=[tool()], samples=[sample])
        written = json.loads(original.to_json())["samples"][0]["response"]
        assert written == {"content": [], "isError": False, **response}
        assert Contract.from_json(original.to_json()) == original


def test_delay_of_a_sample_is_optional() -> None:
    plain = {"tool": "t", "arguments": {}, "response": {"content": [], "isError": False}}
    slow = {**plain, "arguments": {"x": 1}, "delaySeconds": 2.5}
    loaded = contract(tools=[tool()], samples=[plain, slow])
    assert [sample.delay_seconds for sample in loaded.samples] == [None, 2.5]
    assert json.loads(loaded.to_json())["samples"] == [plain, slow]


@pytest.mark.parametrize("delay", [-1, math.inf, math.nan, "soon", True])
def test_delay_has_to_be_a_length_of_time(delay: object) -> None:
    with pytest.raises(ValidationError, match="delaySeconds"):
        contract(tools=[tool()], samples=[{"tool": "t", "response": {}, "delaySeconds": delay}])


def test_declarations_are_sorted() -> None:
    names = [item.name for item in contract(tools=[tool("b"), tool("a")]).tools]
    assert names == ["a", "b"]


def test_invisible_characters_are_written_as_escapes() -> None:
    description = "Zürich 天気\u200b\u202e\U000e0041"
    text = contract(tools=[tool(description=description)]).to_json()
    assert "Zürich 天気\\u200b\\u202e\\udb40\\udc41" in text
    assert Contract.from_json(text).tools[0].description == description


@pytest.mark.parametrize(
    ("annotations", "read_only", "destructive", "idempotent", "open_world"),
    [
        ({}, False, True, False, True),
        ({"destructiveHint": False}, False, False, False, True),
        ({"readOnlyHint": True}, True, False, True, True),
        ({"readOnlyHint": True, "destructiveHint": True}, True, False, True, True),
        ({"idempotentHint": True, "openWorldHint": False}, False, True, True, False),
    ],
)
def test_missing_hints_get_the_defaults_of_the_specification(
    annotations: dict[str, bool],
    read_only: bool,
    destructive: bool,
    idempotent: bool,
    open_world: bool,
) -> None:
    hints = contract(tools=[tool(annotations=annotations)]).tools[0].effective_annotations
    assert hints.is_read_only is read_only
    assert hints.is_destructive is destructive
    assert hints.is_idempotent is idempotent
    assert hints.is_open_world is open_world


def test_calls_match_whatever_the_argument_order_and_number_notation() -> None:
    same: list[Any] = [{"a": 1, "b": [2.0]}, {"b": [2], "a": 1.0}]
    different: list[Any] = [{"a": True, "b": [2]}, {"a": 1, "b": ["2"]}]
    assert len({ToolCall(tool="t", arguments=arguments).key for arguments in same}) == 1
    assert len({ToolCall(tool="t", arguments=arguments).key for arguments in different}) == 2


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("{", "not valid JSON"),
        ('{"formatVersion": NaN}', "NaN is not a JSON value"),
        ("[]", "expected a JSON object"),
        ("{}", "'formatVersion' is missing"),
        ({**MINIMAL, "formatVersion": 2, "new": 1}, "unsupported formatVersion 2"),
        ({**MINIMAL, "formatVersion": True}, "unsupported formatVersion True"),
        ({**MINIMAL, "tool": []}, "tool: Extra inputs are not permitted"),
        ({**MINIMAL, "tools": [{"name": "x"}]}, "tools.0.inputSchema: Field required"),
        ({**MINIMAL, "tools": [tool(), tool()]}, "duplicate tool: 't'"),
        ({**MINIMAL, "samples": [{"tool": "q", "response": {}}]}, "not in the contract: ['q']"),
        (
            {
                **MINIMAL,
                "tools": [tool()],
                "samples": [
                    {"tool": "t", "arguments": {"a": 1, "b": 2}, "response": {}},
                    {"tool": "t", "arguments": {"b": 2, "a": 1}, "response": {}},
                ],
            },
            "duplicate sample call",
        ),
    ],
)
def test_invalid_contracts_are_rejected(content: object, message: str) -> None:
    text = content if isinstance(content, str) else json.dumps(content)
    with pytest.raises(ContractError) as caught:
        Contract.from_json(text)
    assert message in str(caught.value)


@pytest.mark.parametrize("depth", [600, 100_000])
def test_deeply_nested_contracts_are_rejected_in_one_line(depth: int) -> None:
    schema = f'{{"x": {"[" * depth}{"]" * depth}}}'
    text = json.dumps({**MINIMAL, "tools": [tool(inputSchema="?")]}).replace('"?"', schema)
    with pytest.raises(ContractError, match=r"^not a contract: it is nested too deeply$"):
        Contract.from_json(text)


@pytest.mark.parametrize("number", [float("nan"), float("inf")])
def test_numbers_that_json_does_not_have_cannot_be_saved(number: float, tmp_path: Path) -> None:
    unusual = contract(tools=[tool("fine"), tool("odd", inputSchema={"maximum": number})])
    path = tmp_path / "new" / "contract.json"
    with pytest.raises(ContractError, match=r"^tool odd has .*NaN"):
        save_contract(unusual, path)
    assert list(tmp_path.iterdir()) == []


def test_save_and_load(tmp_path: Path) -> None:
    path = tmp_path / "new" / "contract.json"
    original = contract(tools=[tool()])
    save_contract(original, path)
    assert load_contract(path) == original


def test_unreadable_files_are_reported_with_their_path(tmp_path: Path) -> None:
    binary = tmp_path / "binary.json"
    binary.write_bytes(b"\xff\xfe")
    for path in (tmp_path / "missing.json", tmp_path, binary):
        with pytest.raises(ContractError, match="cannot read") as caught:
            load_contract(path)
        assert str(path) in str(caught.value)
