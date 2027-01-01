"""The table that ``verify`` prints."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

import pytest

from helpers import INTEGER, STRING, contract, obj, tool
from mcp_understudy import Severity, diff_contracts
from mcp_understudy.cli import _print_report, _report_json

if TYPE_CHECKING:
    from collections.abc import Callable

    from mcp_understudy import DriftReport

Rows = list[list[str]]
COLOUR = re.compile(r"\x1b\[[\d;]*m")


@pytest.fixture
def show(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., tuple[Rows, list[str]]]:
    """Print a report, and return the cells of the table and the lines below it."""

    def show(report: DriftReport, width: int = 400) -> tuple[Rows, list[str]]:
        monkeypatch.setenv("COLUMNS", str(width))
        _print_report(report, failed=report.exit_code() != 0)
        lines = COLOUR.sub("", capsys.readouterr().out).splitlines()
        rows = [
            [cell.strip() for cell in line.strip("│").split("│")]
            for line in lines
            if line.startswith("│")
        ]
        return rows[1:], [line for line in lines if line[0] not in "│╭├╰┌└"]

    return show


def _diff(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> DriftReport:
    return diff_contracts(contract(tools=before), contract(tools=after))


def _gains(names: str, **parameters: Any) -> DriftReport:
    """A report on tools, one per letter, that all get the same new required parameters."""
    after = obj(*parameters, **parameters)
    return _diff([tool(name) for name in names], [tool(name, inputSchema=after) for name in names])


def test_changes_of_one_tool_are_not_joined(show: Callable[..., tuple[Rows, list[str]]]) -> None:
    rows, below = show(_gains("a", x=STRING, y=STRING))
    assert [row[:3] for row in rows] == [
        ["BREAKING", "tool a", "inputSchema.x"],
        ["BREAKING", "tool a", "inputSchema.y"],
    ]
    assert below == ["FAILED  2 breaking, 0 warning, 0 info"]


def test_the_same_change_of_several_tools_is_one_row(
    show: Callable[..., tuple[Rows, list[str]]],
) -> None:
    rows, below = show(_gains("abc", x=STRING))
    assert [row[:4] for row in rows] == [
        ["BREAKING", "3 tools: a, b, c", "inputSchema.x", "required parameter added"]
    ]
    assert below == [
        "Equal changes share a row: 1 row for 3 changes. Use --json to list each one.",
        "FAILED  3 breaking, 0 warning, 0 info",
    ]


def test_many_tools_are_counted(show: Callable[..., tuple[Rows, list[str]]]) -> None:
    rows, _ = show(_gains("abcde", x=STRING))
    assert rows[0][1] == "5 tools: a, b, c, d, e"
    rows, _ = show(_gains("abcdefg", x=STRING))
    assert rows[0][1] == "7 tools: a, b, c, d, e, …"


def test_changes_that_differ_in_anything_else_keep_their_rows(
    show: Callable[..., tuple[Rows, list[str]]],
) -> None:
    before = [tool(name, inputSchema=obj(x=STRING)) for name in "abcd"]
    after = [
        tool("a", inputSchema=obj(x=INTEGER)),
        tool("b", inputSchema=obj(x={"type": "boolean"})),
        tool("c", inputSchema=obj("x", x=STRING)),
        tool("d", inputSchema=obj(x=STRING, y=STRING)),
    ]
    rows, _ = show(_diff(before, after))
    assert [row[1] for row in rows] == ["tool a", "tool b", "tool c", "tool d"]


def test_only_things_of_one_kind_are_joined(
    show: Callable[..., tuple[Rows, list[str]]],
) -> None:
    resources = [{"uri": f"r://{number}", "name": "r"} for number in range(2)]
    prompts = [{"name": "p", "description": "One."}]
    before = contract(
        tools=[tool("a", description="One."), tool("b", description="One.")],
        resources=resources,
        prompts=prompts,
    )
    after = contract(
        tools=[tool("a", description="Two."), tool("b", description="Two.")],
        prompts=[{"name": "p", "description": "Two."}],
    )
    rows, _ = show(diff_contracts(before, after))
    assert [row[1] for row in rows] == ["2 resources: r://0, r://1", "2 tools: a, b", "prompt p"]


def test_the_same_change_twice_in_one_tool_is_one_row(
    show: Callable[..., tuple[Rows, list[str]]],
) -> None:
    # Options of a union have the same location.
    def union(**limit: int) -> dict[str, Any]:
        options = [obj("kind", kind={"const": kind}, x={**INTEGER, **limit}) for kind in "ab"]
        return tool("t", inputSchema=obj(x={"anyOf": options}))

    report = _diff([union()], [union(maximum=5)])
    assert len(report.changes) == 2
    rows, below = show(report)
    assert [row[1] for row in rows] == ["tool t"]
    assert below == [
        "Equal changes share a row: 1 row for 2 changes. Use --json to list each one.",
        "FAILED  2 breaking, 0 warning, 0 info",
    ]


def test_breaking_rows_come_first(show: Callable[..., tuple[Rows, list[str]]]) -> None:
    before = [tool("a", description="One."), tool("b", description="One."), tool("c"), tool("d")]
    after = [tool("a", description="Two."), tool("b", description="Two.")]
    rows, below = show(_diff(before, after))
    assert [row[:2] for row in rows] == [
        ["BREAKING", "2 tools: c, d"],
        ["WARNING", "2 tools: a, b"],
    ]
    assert below[0].startswith("Equal changes share a row: 2 rows for 4 changes.")


def test_no_breaking_row_is_left_out(show: Callable[..., tuple[Rows, list[str]]]) -> None:
    rows, _ = show(_gains("a", **{f"p{number}": STRING for number in range(300)}))
    assert len(rows) == 300


def test_names_from_the_server_stay_visible_text(
    show: Callable[..., tuple[Rows, list[str]]],
) -> None:
    rows, _ = show(_diff([tool("[red]a"), tool("b\u200b")], []))
    assert rows[0][1] == "2 tools: [red]a, b\\u200b"


def test_json_still_lists_every_change() -> None:
    report = _gains("abc", x=STRING)
    data = json.loads(_report_json(report, exit_code=1))
    assert [change["name"] for change in data["changes"]] == ["a", "b", "c"]
    assert data["counts"] == {"breaking": 3, "warning": 0, "info": 0}
    assert len(report.of(Severity.BREAKING)) == 3
