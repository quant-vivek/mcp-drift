"""Contract testing, schema-drift detection and offline mocking for MCP servers."""

from mcp_drift.differ import (
    Change,
    ChangeKind,
    DriftReport,
    Severity,
    description_drift,
    diff_contracts,
)
from mcp_drift.models import (
    Contract,
    ContractError,
    load_contract,
    save_contract,
)

__version__ = "0.1.0"

__all__ = [
    "Change",
    "ChangeKind",
    "Contract",
    "ContractError",
    "DriftReport",
    "Severity",
    "__version__",
    "description_drift",
    "diff_contracts",
    "load_contract",
    "save_contract",
]
