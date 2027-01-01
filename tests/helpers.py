"""Shared builders for contracts and schemas."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from mcp_understudy import Change, Contract, DriftReport, Severity, diff_contracts

EXAMPLE = Path(__file__).parent.parent / "examples" / "weather.drift.json"
SERVER_SCRIPT = Path(__file__).parent / "weather_server.py"
RAW_SERVER_SCRIPT = Path(__file__).parent / "raw_server.py"
MCP_UNDERSTUDY = str(Path(sys.executable).parent / "mcp-understudy")

STRING: dict[str, Any] = {"type": "string"}
INTEGER: dict[str, Any] = {"type": "integer"}
NULL: dict[str, Any] = {"type": "null"}


def contract(**sections: Any) -> Contract:
    """A contract for a minimal server, with the given sections."""
    return Contract.model_validate({"server": {"name": "test", "version": "1"}, **sections})


def tool(name: str = "t", **fields: Any) -> dict[str, Any]:
    """A tool declaration without parameters, unless ``inputSchema`` is given."""
    return {"name": name, "inputSchema": {"type": "object"}, **fields}


def obj(*required: str, **properties: Any) -> dict[str, Any]:
    """An object schema."""
    return {"type": "object", "properties": properties, "required": list(required)}


def diff_tools(before: dict[str, Any], after: dict[str, Any], **options: float) -> DriftReport:
    return diff_contracts(contract(tools=[before]), contract(tools=[after]), **options)


def diff_input(before: object, after: object) -> DriftReport:
    """Compare a tool with a parameter ``x`` of one schema or another."""
    return diff_tools(tool(inputSchema=obj(x=before)), tool(inputSchema=obj(x=after)))


def diff_output(before: object, after: object) -> DriftReport:
    """Compare a tool with a result field ``x`` of one schema or another."""
    return diff_tools(tool(outputSchema=obj(x=before)), tool(outputSchema=obj(x=after)))


def worst(report: DriftReport) -> Severity | None:
    return report.changes[0].severity if report.changes else None


def only(report: DriftReport) -> Change:
    """The single change in a report."""
    (change,) = report.changes
    return change
