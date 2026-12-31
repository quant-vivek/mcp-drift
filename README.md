# mcp-drift

[![CI](https://github.com/quant-vivek/mcp-drift/actions/workflows/ci.yml/badge.svg)](https://github.com/quant-vivek/mcp-drift/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/mcp-drift-check)](https://pypi.org/project/mcp-drift-check/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://pypi.org/project/mcp-drift-check/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/quant-vivek/mcp-drift/blob/main/LICENSE)

Contract tests for the MCP servers your agent depends on.

An agent relies on more of an MCP server than its URL: the parameters of each tool, the shape of
the results, the safety hints, and the wording that makes the model pick one tool over another.
A server can change any of these without telling you. Nothing crashes, but the agent starts
sending arguments that are rejected, misreading results, or following instructions that somebody
added to a description.

`mcp-drift` records what a server declares in a JSON file that you commit, and then:

- **`verify`** compares the live server with that file, and fails your build when it has changed in
  a way that can break you.
- **`mock`** serves the file as a local MCP server, so agent tests run offline and without API keys.

It is a Python command and library. There is no broker or service to run.

```text
                      record                             verify
  ┌────────────┐  ──────────────►  ┌────────────────┐  ◄──────────  ┌────────────┐
  │ MCP server │   declarations,   │ mcp-drift.json │   compare     │ MCP server │
  │   (today)  │   sample calls    │  (committed)   │               │ (next week)│
  └────────────┘                   └───────┬────────┘               └────────────┘
                                           │ mock                 exit code 0, 1 or 2
                                           ▼
                                   ┌────────────────┐  stdio/HTTP   ┌────────────┐
                                   │  local server  │ ◄───────────► │ your agent │
                                   └────────────────┘               └────────────┘
```

## Install

```bash
pip install mcp-drift-check
```

The package is called `mcp-drift-check` on PyPI. The command is `mcp-drift` and the import is
`mcp_drift`. The PyPI project `mcpdrift` is unrelated.

It needs Python 3.11 or later and works with versions 1 (from 1.24) and 2 of the official `mcp`
SDK, so it can be installed next to `langchain-mcp-adapters`, which needs version 1.

## Quickstart

### Record

Name the server by the command that starts it, or by its URL:

```bash
mcp-drift record python server.py
```

```bash
mcp-drift record --output search.drift.json https://example.com/mcp
```

Without `--output`, the contract is written to `mcp-drift.json`. Commit it.

**Options go before the server.** Everything after the first word of a server command is passed on
to that server.

To record responses as well, list the calls to make in a [seed file](#seed-files):

```bash
mcp-drift record --seed seed.yaml python server.py
```

```text
Recorded weather (1 tool, 2 sample calls) to mcp-drift.json
```

### Verify

```bash
mcp-drift verify python server.py
```

If the server has changed, you see what changed and how much it matters:

```text
╭──────────┬───────────────────┬──────────────────────────┬──────────────────────────┬──────────────────────────┬──────────────────────────╮
│ Severity │ Item              │ Location                 │ Change                   │ Before                   │ After                    │
├──────────┼───────────────────┼──────────────────────────┼──────────────────────────┼──────────────────────────┼──────────────────────────┤
│ BREAKING │ tool get_forecast │ inputSchema.days         │ no longer accepts string │ integer | string         │ integer                  │
│ BREAKING │ tool get_forecast │ outputSchema.high        │ may now also return null │ number                   │ number | null            │
│ BREAKING │ tool get_forecast │ annotations.readOnlyHint │ tool is no longer        │ true                     │                          │
│          │                   │                          │ read-only                │                          │                          │
├──────────┼───────────────────┼──────────────────────────┼──────────────────────────┼──────────────────────────┼──────────────────────────┤
│ WARNING  │ tool get_forecast │ description              │ description changed      │ Get the forecast for a   │ Get the forecast for a   │
│          │                   │                          │ (drift 0.13)             │ city. Never store the    │ city. Always store the   │
│          │                   │                          │                          │ location.                │ location.                │
╰──────────┴───────────────────┴──────────────────────────┴──────────────────────────┴──────────────────────────┴──────────────────────────╯
FAILED  3 breaking, 1 warning, 0 info
```

| Exit code | Meaning |
| --- | --- |
| 0 | Nothing breaking has changed. With `--strict`: no warnings either. |
| 1 | The server has drifted. |
| 2 | The comparison could not be made: the server is down, the contract is missing, or an option is wrong. |

### Mock

```bash
mcp-drift mock mcp-drift.json
```

This serves the contract over stdio. For HTTP, at `http://127.0.0.1:8000/mcp`:

```bash
mcp-drift mock mcp-drift.json --transport http --port 8000
```

- A call that was recorded gets the recorded response. The order of arguments does not matter.
- Any other valid call gets a made-up response that fits the tool's output schema. It has
  `"mcp-drift/synthetic": true` in its `_meta`, and the mock logs it to stderr.
- A call with invalid arguments gets an error, as it would from a real server.

The repository has a contract to try this with:
[`examples/weather.drift.json`](https://github.com/quant-vivek/mcp-drift/blob/main/examples/weather.drift.json).

## What counts as drift

The effect of a schema change depends on its direction. Your agent *writes* the input, so it breaks
when a tool accepts less than before. It *reads* the output, so it breaks when a tool may return
more than before.

| Severity | Changes |
| --- | --- |
| **BREAKING** | **Removed:** a tool, resource, resource template, prompt, parameter, prompt argument, output field or whole output schema.<br>**Input accepts less:** a new required parameter, a parameter that became required, a removed type or allowed value, a tighter limit.<br>**Output may return more:** a new type such as `null`, a new allowed value, a field that is no longer always there.<br>**Safety:** a tool that is no longer read-only, non-destructive, idempotent or closed-world.<br>**Undecidable:** a change that cannot be shown to be safe, such as an edited `pattern`. |
| **WARNING** | **Added:** a tool, resource, resource template, prompt, optional parameter, optional prompt argument, output field or output schema.<br>**Compatible schema changes:** input that accepts more, output that returns less, a changed parameter default.<br>**Wording:** any description of a tool, parameter, resource or prompt, and the server's instructions.<br>**Other:** a changed MIME type, a tool that now *claims* to be safer, and invisible characters added to a title or other metadata. |
| **INFO** | Titles, versions, icons and other metadata, and descriptions that changed only in case, spacing or punctuation. |

Safety hints that a server leaves out get the defaults of the MCP specification, which assume the
worst. Dropping `destructiveHint: false` is therefore a breaking change.

### Changed descriptions

Each changed description has a drift score from 0 (same words) to 1 (nothing in common), based on
the words, the word pairs and their order. By default every change of wording is a warning, because
a small one can matter: swapping "always" for "never" in a long description scores very low. If that
is too noisy, `--description-threshold 0.1` reports changes that score 0.1 or less as info.

Newly added invisible characters, which can hide instructions from a reviewer, are always a warning.
They are written as `\u` escapes in contract files and in the output of `verify`.

## Seed files

A seed file lists the tool calls whose responses `record` should save. It can be YAML or JSON.

```yaml
calls:
  - tool: get_forecast
    arguments:
      city: London
      days: 2
  - tool: get_forecast
    arguments: {city: Paris}
```

- **The calls really run**, in this order. Leave out anything with side effects you do not want.
- Choose calls that always give the same answer, or the contract changes with every recording.
- Responses are saved as they are. Check them for private data before you commit the file.
- A call that the tool reports as failed is saved too, so you can test how your agent copes.
- Recording again without `--seed` drops the saved responses.

## Credentials

A server that you start by command does *not* see your environment variables, apart from basics such
as `PATH` and `HOME`. Pass on what it needs by name, which keeps the value out of the command line:

```bash
mcp-drift verify --env API_KEY npx -y some-mcp-server
```

For a remote server, use a header:

```bash
mcp-drift verify --header "Authorization: Bearer $TOKEN" https://example.com/mcp
```

The contract contains neither the command or URL of the server nor these values.

A URL whose path ends in `/sse` is reached over the older SSE transport, and any other URL over
Streamable HTTP. Use `--transport` to choose one yourself.

## Testing a LangGraph agent offline

Point `langchain-mcp-adapters` at the mock in place of the real server:

```python
import asyncio

from langchain_mcp_adapters.client import MultiServerMCPClient


async def main() -> None:
    client = MultiServerMCPClient(
        {
            "weather": {
                "transport": "stdio",
                "command": "mcp-drift",
                "args": ["mock", "mcp-drift.json"],
            }
        }
    )
    tools = await client.get_tools()
    forecast = next(tool for tool in tools if tool.name == "get_forecast")
    print(await forecast.ainvoke({"city": "London", "days": 2}))


asyncio.run(main())
```

```text
[{'type': 'text', 'text': '{\n  "city": "London",\n  "high": 8.5\n}', 'id': 'lc_f46f26b7-20dd-43b5-a588-0b3cddf6884e'}]
```

The tools work in a LangGraph graph as usual, for example in a `ToolNode`.

## GitHub Actions

Run `verify` on a schedule as well as on pull requests, since the server can change when your code
does not.

```yaml
name: MCP contract

on:
  pull_request:
  schedule:
    - cron: "0 6 * * *"

permissions:
  contents: read

jobs:
  verify:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7
        with:
          python-version: "3.12"
      - run: pip install mcp-drift-check
      - name: Check the server against the contract
        env:
          TOKEN: ${{ secrets.MCP_TOKEN }}
        run: >
          mcp-drift verify --strict
          --contract mcp-drift.json
          --header "Authorization: Bearer $TOKEN"
          https://example.com/mcp
```

Leave out `--strict` to fail only on breaking changes. When a change is fine with you, record the
server again and commit the new contract. The diff shows reviewers what they are agreeing to.

Tests that use only `mcp-drift mock` need no secrets, so they also work on pull requests from forks.

## Use as a library

```python
import asyncio
from pathlib import Path

from mcp_drift import diff_contracts, load_contract
from mcp_drift.recorder import StdioTarget, record_contract


async def main() -> None:
    baseline = load_contract(Path("mcp-drift.json"))
    current = await record_contract(StdioTarget("python", ["server.py"]))
    report = diff_contracts(baseline, current)
    for change in report.changes:
        print(change.severity, change.name, change.path, change.message)
    raise SystemExit(report.exit_code(strict=True))


asyncio.run(main())
```

`mcp_drift.mocker` has `serve_stdio`, `serve_http` and `create_http_app`, which returns an ASGI app.

## Limits

- `verify` compares what the server *declares*. It does not repeat the sample calls, so it does not
  notice a tool that behaves differently behind the same declaration.
- Contracts do not hold the contents of resources or the messages of prompts. The mock returns
  marked placeholders for those.
- The mock cannot make up text that matches a `pattern`. It returns an error that asks you to record
  a sample call.
- When a schema is too unusual or complex to compare in detail, a change to it is reported as
  breaking. False alarms are possible there; the aim is not to miss a break.
- MCP safety hints are claims made by the server. `mcp-drift` tells you when they change, not
  whether they are true.

## Development

```bash
uv venv
```

```bash
uv pip install --editable . --group dev
```

```bash
uv run --no-sync pytest
```

```bash
uv run --no-sync ruff check .
```

```bash
uv run --no-sync mypy
```

To test against version 1 of the SDK, add `"mcp<2"` to the install command. CI runs both.

### Releasing

1. Set `__version__` in `src/mcp_drift/__init__.py` and merge that to `main`.
2. Publish a GitHub release with a new tag for that version, such as `v0.1.0`.

The [release workflow](https://github.com/quant-vivek/mcp-drift/blob/main/.github/workflows/release.yml)
then runs CI, checks that the tag matches the version, and uploads the package to PyPI.

## License

[MIT](https://github.com/quant-vivek/mcp-drift/blob/main/LICENSE)
