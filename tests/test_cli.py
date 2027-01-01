"""The command line: exit codes, messages and output."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import fields
from typing import TYPE_CHECKING, Any

import pytest
from typer.testing import CliRunner

from helpers import EXAMPLE, MCP_UNDERSTUDY, RAW_SERVER_SCRIPT, SERVER_SCRIPT, contract, tool
from mcp_understudy import (
    Change,
    ChangeKind,
    DriftReport,
    Severity,
    _sdk,
    load_contract,
    save_contract,
)
from mcp_understudy.cli import _crop_to_difference, _report_json, app

if TYPE_CHECKING:
    from pathlib import Path

SERVER = (sys.executable, str(SERVER_SCRIPT))
RAW_SERVER = (sys.executable, str(RAW_SERVER_SCRIPT))


def run(*arguments: object) -> Any:
    """Run the command in this process."""
    return CliRunner().invoke(app, [str(argument) for argument in arguments])


def _write(path: Path, *tools: dict[str, Any]) -> Path:
    save_contract(contract(tools=list(tools)), path)
    return path


@pytest.fixture(scope="module")
def recorded(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A contract recorded from the real test server."""
    path = tmp_path_factory.mktemp("recorded") / "contract.json"
    result = run("record", "--output", path, *SERVER)
    assert result.exit_code == 0, result.output
    return path


# -- exit codes of verify ----------------------------------------------------------------


def test_verify_passes_for_an_unchanged_server(recorded: Path) -> None:
    result = run("verify", "--strict", "-c", recorded, *SERVER)
    assert result.exit_code == 0, result.output
    assert "No drift" in result.output


def test_verify_fails_for_a_drifted_server(recorded: Path) -> None:
    result = run("verify", "-c", recorded, "--env", "DRIFTED=1", *SERVER)
    assert result.exit_code == 1, result.output
    for text in ("BREAKING", "required parameter added", "no longer", "FAILED  2 breaking"):
        assert text in result.output


def test_verify_over_http_and_sse(
    recorded: Path, http_server_url: str, sse_server_url: str
) -> None:
    # The transport of a URL is worked out from its path.
    for url in (http_server_url, sse_server_url):
        result = run("verify", "-c", recorded, "-H", "X-Test: 1", url)
        assert result.exit_code == 0, result.output


def _raw_contract(path: Path, protocol_version: str, *names: str) -> Path:
    """What a client that uses this protocol version would have recorded from the raw server."""
    server = {"name": "raw", "version": "1", "protocolVersion": protocol_version}
    tools = [tool(name) for name in ("echo", "refuse", "garble", *names)]
    save_contract(contract(server=server, tools=tools), path)
    return path


@pytest.mark.parametrize("options", [(), ("--replay",)], ids=["declared", "replay"])
def test_verify_compares_over_the_protocol_of_the_contract(
    tmp_path: Path, options: tuple[str, ...]
) -> None:
    path = _raw_contract(tmp_path / "contract.json", "2025-06-18", "old_only")
    result = run("verify", "--strict", *options, "-c", path, *RAW_SERVER)
    assert result.exit_code == 0, result.output
    assert "No drift" in result.output


def test_verify_when_the_contract_uses_a_newer_protocol(tmp_path: Path) -> None:
    path = _raw_contract(tmp_path / "contract.json", "2026-07-28", "new_only")
    result = run("verify", "-c", path, *RAW_SERVER)
    if _sdk.IS_V2:
        assert result.exit_code == 0, result.output
        return
    # The server shows this client other tools. That says nothing about whether it has changed.
    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert "recorded over MCP protocol 2026-07-28" in result.stderr
    assert "BREAKING" not in result.output


def test_verify_passes_over_an_older_protocol_if_nothing_differs(tmp_path: Path) -> None:
    path = tmp_path / "contract.json"
    assert run("record", "-o", path, *SERVER).exit_code == 0
    data = json.loads(path.read_text())
    data["server"]["protocolVersion"] = "2026-07-28"
    path.write_text(json.dumps(data))
    result = run("verify", "--strict", "-c", path, *SERVER)
    assert result.exit_code == 0, result.output


def test_warnings_fail_only_when_strict(tmp_path: Path) -> None:
    before = _write(tmp_path / "before.json", tool(description="Returns one two three four."))
    after = _write(tmp_path / "after.json", tool(description="Returns one two three five."))
    verify = ("verify", "-c", before)
    mock = (MCP_UNDERSTUDY, "mock", after)
    assert run(*verify, *mock).exit_code == 0
    assert run(*verify, "--strict", *mock).exit_code == 1
    assert run(*verify, "--strict", "--description-threshold", "0.9", *mock).exit_code == 0


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (("verify", "-c", "missing.json", "server"), "cannot read missing.json"),
        (("record", "no-such-command"), "no-such-command"),
        (("record", sys.executable, "-c", "pass"), "onnection closed"),
        (("record", "http://127.0.0.1:9/mcp"), "cannot record http://127.0.0.1:9/mcp"),
        (("mock", "missing.json"), "cannot read missing.json"),
    ],
)
def test_exit_code_2_when_the_command_cannot_do_its_job(
    arguments: tuple[str, ...],
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    result = run(*arguments)
    assert result.exit_code == 2, result.output
    assert message in result.output
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "arguments",
    [
        ("verify",),
        ("record", "http://host.test/mcp", "-o", "after-the-url.json"),
        ("record", "--header", "no colon", "http://host.test/mcp"),
        ("record", "--header", "X-Test: 1", "python"),
        ("record", "--transport", "sse", "python"),
        ("record", "--env", "A=1", "http://host.test/mcp"),
        ("record", "--env", "NOT_IN_THE_ENVIRONMENT", "python"),
        ("record", "--env", "=1", "python"),
        ("record", "--timeout", "0", "python"),
        ("verify", "--description-threshold", "2", "python"),
        ("mock", "--port", "0"),
    ],
)
def test_usage_errors(arguments: tuple[str, ...]) -> None:
    assert run(*arguments).exit_code == 2


def test_header_errors_do_not_repeat_the_value() -> None:
    result = run("record", "--header", "do-not-show", "http://host.test/mcp")
    assert result.exit_code == 2
    assert "do-not-show" not in result.output


def test_version() -> None:
    result = run("--version")
    assert result.exit_code == 0
    assert result.output.startswith("mcp-understudy ")


# -- verify --json -----------------------------------------------------------------------


def test_json_for_an_unchanged_server(recorded: Path) -> None:
    result = run("verify", "--json", "--strict", "-c", recorded, *SERVER)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "formatVersion": 1,
        "failed": False,
        "exitCode": 0,
        "counts": {"breaking": 0, "warning": 0, "info": 0},
        "changes": [],
    }


def test_json_lists_every_field_of_every_change(tmp_path: Path) -> None:
    before = _write(tmp_path / "before.json", tool(description="One two three."), tool("gone"))
    after = _write(tmp_path / "after.json", tool(description="One two four."))
    verify = ("verify", "--json", "-c", before)
    mock = (MCP_UNDERSTUDY, "mock", after)
    result = run(*verify, *mock)
    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout)
    assert (report["failed"], report["exitCode"]) == (True, 1)
    assert report["counts"]["breaking"] == 1
    assert report["counts"]["warning"] == 1
    assert sum(report["counts"].values()) == len(report["changes"])
    assert all(set(c) == {field.name for field in fields(Change)} for c in report["changes"])
    removed, reworded = report["changes"][:2]
    assert (removed["severity"], removed["kind"], removed["name"]) == (
        "breaking",
        "removed",
        "gone",
    )
    assert (reworded["before"], reworded["after"]) == ("One two three.", "One two four.")
    assert 0 < reworded["drift"] < 1


def test_json_follows_strict_and_the_description_threshold(tmp_path: Path) -> None:
    before = _write(tmp_path / "before.json", tool(description="Returns one two three four."))
    after = _write(tmp_path / "after.json", tool(description="Returns one two three five."))
    mock = (MCP_UNDERSTUDY, "mock", after)
    for options, code in (
        ((), 0),
        (("--strict",), 1),
        (("--strict", "--description-threshold", "0.9"), 0),
    ):
        result = run("verify", "--json", "-c", before, *options, *mock)
        report = json.loads(result.stdout)
        assert (result.exit_code, report["exitCode"], report["failed"]) == (code, code, bool(code))


def test_json_leaves_stdout_empty_when_the_comparison_fails(tmp_path: Path) -> None:
    result = run("verify", "--json", "-c", tmp_path / "missing.json", "server")
    assert (result.exit_code, result.stdout) == (2, "")
    assert "cannot read" in result.stderr


def test_json_is_harmless_and_lossless_for_hostile_text() -> None:
    # Escape sequences, invisible characters, a lone surrogate, and the ``##`` that starts a
    # command in the logs of GitHub Actions and Azure Pipelines, wherever it is on the line.
    text = (
        "\x1b[2J \x7f \x9b \u200b \u3164 \U000e0041 \ud800 \n::error::x\r##[error] ###vso[x] \\##"
    )
    change = Change(
        Severity.INFO, ChangeKind.ADDED, "tool", text, text, text, {text: [text]}, float("nan")
    )
    output = _report_json(DriftReport((change,)), exit_code=0)
    assert output.replace("\n", "").isprintable()
    assert output.isascii()
    assert "##" not in output
    assert not any(line.lstrip().startswith("::") for line in output.splitlines())

    (shown,) = json.loads(output, parse_constant=pytest.fail)["changes"]
    assert [shown["name"], shown["path"], shown["message"]] == [text] * 3
    assert shown["before"] == {text: [text]}
    assert shown["after"] == "NaN"  # JSON has no such number.


# -- verify --replay ---------------------------------------------------------------------


@pytest.fixture
def two_forecasts(tmp_path: Path) -> Path:
    """A contract with two recorded calls to one tool."""
    seed, output = tmp_path / "seed.yaml", tmp_path / "sampled.json"
    seed.write_text(
        "calls:\n  - {tool: forecast, arguments: {city: Oslo}}\n"
        "  - {tool: forecast, arguments: {city: Bergen}}\n"
    )
    result = run("record", "-o", output, "--seed", seed, *SERVER)
    assert result.exit_code == 0, result.output
    return output


def test_replay_of_an_unchanged_server(two_forecasts: Path) -> None:
    result = run("verify", "--replay", "--strict", "-c", two_forecasts, *SERVER)
    assert result.exit_code == 0, result.output
    assert "Replayed 2 of 2 sample calls" in result.output
    assert "No drift" in result.output


@pytest.fixture
def changed_forecast(two_forecasts: Path, tmp_path: Path) -> Path:
    """The same contract, but the second result has lost a field."""
    changed = tmp_path / "changed.json"
    text = two_forecasts.read_text()
    arguments, response = '"city": "Bergen"\n', '"city": "Bergen",\n'
    assert text.count(arguments) == text.count(response) == 1
    changed.write_text(text.replace(response, ""))
    return changed


def test_replay_finds_a_changed_result(two_forecasts: Path, changed_forecast: Path) -> None:
    verify = ("verify", "-c", two_forecasts)
    mock = (MCP_UNDERSTUDY, "mock", changed_forecast)
    # Only running the calls shows it, and that has to be asked for.
    assert run(*verify, *mock).exit_code == 0
    result = run(*verify, "--replay", *mock)
    assert result.exit_code == 1, result.output
    assert "samples[1]" in result.output
    assert "samples[0]" not in result.output
    assert "Bergen" not in result.output


def test_replay_with_json(two_forecasts: Path, changed_forecast: Path) -> None:
    mock = (MCP_UNDERSTUDY, "mock", changed_forecast)
    result = run("verify", "--json", "--replay", "-c", two_forecasts, *mock)
    assert result.exit_code == 1, result.output
    report = json.loads(result.stdout)  # Fails if anything else is on stdout.
    assert "Replayed 2 of 2 sample calls" in result.stderr
    (change,) = (change for change in report["changes"] if change["kind"] == "behaviour")
    assert (change["severity"], change["name"]) == ("breaking", "forecast")
    assert change["path"].startswith("samples[1]")


def test_replay_skips_tools_that_are_gone(two_forecasts: Path, tmp_path: Path) -> None:
    other = _write(tmp_path / "other.json", tool("other"))
    result = run("verify", "--replay", "-c", two_forecasts, MCP_UNDERSTUDY, "mock", other)
    assert result.exit_code == 1, result.output
    assert "Replayed 0 of 2 sample calls" in result.output
    assert "tool removed" in result.output


def test_replay_without_samples_says_so(recorded: Path) -> None:
    result = run("verify", "--replay", "-c", recorded, *SERVER)
    assert result.exit_code == 0, result.output
    assert "Nothing was replayed" in result.output


def test_replay_of_an_unreachable_server(two_forecasts: Path) -> None:
    result = run("verify", "--replay", "-c", two_forecasts, sys.executable, "-c", "pass")
    assert result.exit_code == 2, result.output


# -- record ------------------------------------------------------------------------------


def test_record_with_a_seed_file(tmp_path: Path) -> None:
    seed, output = tmp_path / "seed.yaml", tmp_path / "new" / "contract.json"
    seed.write_text(
        "calls:\n  - tool: forecast\n    arguments: {city: Oslo, day: 2026-01-15}\n  - tool: fail\n"
    )
    result = run("record", "-o", output, "--seed", seed, *SERVER)
    assert result.exit_code == 0, result.output
    assert "2 sample calls" in result.output
    assert "1 sample call(s) returned an error, recorded as is: fail" in result.output
    assert [sample.tool for sample in load_contract(output).samples] == ["forecast", "fail"]

    result = run("record", "-o", output, *SERVER)
    assert "Dropped 2 sample call(s) from the previous file" in result.output
    assert load_contract(output).samples == []


def test_record_keeps_everything_but_the_call_that_got_no_answer(tmp_path: Path) -> None:
    seed, output = tmp_path / "seed.yaml", tmp_path / "contract.json"
    seed.write_text("calls: [{tool: refuse}, {tool: echo}]")
    result = run("record", "-o", output, "--seed", seed, *RAW_SERVER)
    assert result.exit_code == 1, result.output
    assert "1 sample call)" in result.stdout
    assert "1 sample call(s) got no usable answer and were left out" in result.stderr
    assert "refuse: this client cannot do that" in result.stderr
    assert [sample.tool for sample in load_contract(output).samples] == ["echo"]


def test_record_passes_on_named_environment_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PASSED_ON", "from-outside")
    seed, output = tmp_path / "seed.yaml", tmp_path / "contract.json"
    seed.write_text("calls: [{tool: read_env, arguments: {name: PASSED_ON}}]")
    result = run("record", "-o", output, "-s", seed, "-e", "PASSED_ON", *SERVER)
    assert result.exit_code == 0, result.output
    assert "from-outside" in str(load_contract(output).samples[0].response.content)


def test_record_accepts_a_command_line_in_one_argument(tmp_path: Path) -> None:
    output = tmp_path / "contract.json"
    result = run("record", "-o", output, f'"{SERVER[0]}" "{SERVER[1]}"')
    assert result.exit_code == 0, result.output


def test_failed_record_leaves_the_old_file_alone(tmp_path: Path) -> None:
    path = _write(tmp_path / "contract.json", tool())
    before = path.read_bytes()
    assert run("record", "-o", path, sys.executable, "-c", "pass").exit_code == 2
    assert path.read_bytes() == before


def test_invalid_seed_file(tmp_path: Path) -> None:
    seed = tmp_path / "seed.yaml"
    seed.write_text("calls: [{tol: forecast}]")
    result = run("record", "-o", tmp_path / "out.json", "--seed", seed, *SERVER)
    assert result.exit_code == 2
    assert "calls.0.tool: Field required" in result.output


# -- output ------------------------------------------------------------------------------


def test_hostile_text_cannot_control_the_terminal(tmp_path: Path) -> None:
    text = "x " * 300
    before = _write(tmp_path / "before.json", tool(description=f"{text}end"))
    hostile = f"{text}end \x1b[31mINJECTED [bold]markup[/bold]\x1b]0;title\x07 \u200b"
    after = _write(tmp_path / "after.json", tool(description=hostile), tool("[red]name\x1b[2J"))
    result = run("verify", "-c", before, MCP_UNDERSTUDY, "mock", after)
    assert result.exit_code == 0, result.output
    assert not {"\x1b", "\x07", "\u200b"} & set(result.stdout)
    # The markup is shown and not applied, and the edit at the far end was not cut off.
    assert "[red]name" in result.stdout
    assert "INJECTED" in result.stdout


def test_cropping_keeps_the_difference() -> None:
    start, end = "a" * 500, "b" * 500
    before, after = _crop_to_difference(start + end, f"{start}EDIT{end}")
    assert "EDIT" in after
    assert after.startswith("…")
    assert after.endswith("…")
    assert max(len(before), len(after)) < 100
    assert _crop_to_difference("short", "text") == ("short", "text")


def test_cropping_when_one_text_continues_the_other() -> None:
    before, after = _crop_to_difference("a" * 300, "a" * 300 + "EDIT")
    assert after.endswith("EDIT")
    assert len(before) < len(after) < 100


def test_mock_strict_refuses_unrecorded_calls(tmp_path: Path) -> None:
    seed, output = tmp_path / "seed.yaml", tmp_path / "contract.json"
    seed.write_text("calls: [{tool: get_forecast, arguments: {city: Oslo}}]")
    mock = (MCP_UNDERSTUDY, "mock", EXAMPLE)
    for options, is_error in (((), False), (("--strict",), True)):
        result = run("record", "-o", output, "--seed", seed, *mock, *options)
        assert result.exit_code == 0, result.output
        assert load_contract(output).samples[0].response.is_error is is_error


def test_mock_keeps_stdout_for_the_protocol() -> None:
    # With no client, stdin ends at once and the server stops without having said anything.
    process = subprocess.run(
        [MCP_UNDERSTUDY, "mock", str(EXAMPLE)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert (process.returncode, process.stdout) == (0, b"")
