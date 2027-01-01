"""Runs the files in ``examples/`` and keeps the code and output in the README equal to them."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import EXAMPLE, MCP_UNDERSTUDY
from mcp_understudy import _sdk

ROOT = Path(__file__).parent.parent
EXAMPLES = EXAMPLE.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")


def _run(folder: Path, *command: str) -> subprocess.CompletedProcess[str]:
    """Run a command as a user would, with mcp-understudy on the PATH."""
    environment = {
        **{name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")},
        "PATH": os.pathsep.join([str(Path(MCP_UNDERSTUDY).parent), os.environ["PATH"]]),
        "COLUMNS": "240",  # Wide enough not to break the lines of a table.
    }
    return subprocess.run(
        command, cwd=folder, env=environment, capture_output=True, text=True, timeout=120
    )


@pytest.fixture
def copies(tmp_path: Path) -> Path:
    """The examples in a folder of their own, away from the configuration of this project."""
    for source in EXAMPLES.iterdir():
        if source.is_file():
            shutil.copy(source, tmp_path)
    return tmp_path


@pytest.mark.parametrize("name", sorted(path.name for path in EXAMPLES.glob("test_*.py")))
def test_example_tests_pass(copies: Path, name: str) -> None:
    result = _run(copies, sys.executable, "-m", "pytest", "-W", "error::ResourceWarning", name)
    assert result.returncode == 0, result.stdout + result.stderr
    assert " passed" in result.stdout


def test_langgraph_example_prints_what_the_readme_shows(copies: Path) -> None:
    pytest.importorskip("langchain_mcp_adapters.client")
    result = _run(copies, sys.executable, "langgraph_tools.py")
    assert result.returncode == 0, result.stderr
    assert _without_ids(result.stdout) in _without_ids(README)


def _without_ids(text: str) -> str:
    """LangChain gives each block of content a random id."""
    return re.sub(r"lc_[0-9a-f-]+", "lc_", text)


def test_quickstart_passes_for_the_example(copies: Path) -> None:
    result = _verify_against_mock_of(copies, "weather.drift.json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASSED  0 breaking, 0 warning" in result.stdout
    # Version 1 cannot serve the title of a server, which adds a line. Windows gets simpler lines.
    if _sdk.IS_V2 and sys.platform != "win32":
        assert _without_dates(result.stdout) in _without_dates(README)


def _without_dates(text: str) -> str:
    """Versions of the protocol are dates, and the SDK decides which one is used."""
    return re.sub(r"\d{4}-\d{2}-\d{2}", "(date)", text)


def test_quickstart_finds_the_drift_in_the_changed_example(copies: Path) -> None:
    result = _verify_against_mock_of(copies, "weather-changed.drift.json")
    assert result.returncode == 1, result.stdout + result.stderr
    # The picture in the README shows this output.
    assert "FAILED  3 breaking, 1 warning" in result.stdout
    for shown in (
        "maximum changed",
        "may now also return null",
        "tool is no longer read-only",
        "description changed",
        "version changed",
    ):
        assert shown in result.stdout


def _verify_against_mock_of(folder: Path, name: str) -> subprocess.CompletedProcess[str]:
    command = f"mcp-understudy verify --contract weather.drift.json mcp-understudy mock {name}"
    assert command in README
    return _run(folder, MCP_UNDERSTUDY, *command.split()[1:])


def test_python_in_the_readme_comes_from_the_examples() -> None:
    blocks = re.findall(r"^```python\n(.*?)^```", README, flags=re.MULTILINE | re.DOTALL)
    sources = [path.read_text(encoding="utf-8") for path in EXAMPLES.glob("*.py")]
    assert blocks
    for block in blocks:
        assert any(block in source for source in sources), block
