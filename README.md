# mcp-understudy

[![CI](https://github.com/quant-vivek/mcp-understudy/actions/workflows/ci.yml/badge.svg)](https://github.com/quant-vivek/mcp-understudy/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/mcp-understudy)](https://pypi.org/project/mcp-understudy/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://pypi.org/project/mcp-understudy/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/quant-vivek/mcp-understudy/blob/main/LICENSE)

Record an MCP server once. Test your agent against the stand-in, and find out when the real one
changes.

An understudy learns the part and steps in when the actor is away. `mcp-understudy` does that for
the MCP servers your agent depends on. It records what a server declares in a JSON file that you
commit, and then:

- **`mock`** serves that file as a local MCP server, so agent tests run offline and without API keys.
- **`verify`** compares the live server with the file, and fails your build when it has changed in a
  way that can break you.

The second matters because an agent relies on more of a server than its URL: the parameters of each
tool, the shape of the results, the safety hints, and the wording that makes the model pick one tool
over another. A server can change any of these without telling you. Nothing crashes, but the agent
starts sending arguments that are rejected, misreading results, or following instructions that
somebody added to a description.

It is a Python command and library. There is no broker or service to run.

```text
                      record                                  verify
  ┌────────────┐  ──────────────►  ┌─────────────────────┐  ◄──────────  ┌─────────────┐
  │ MCP server │   declarations,   │ mcp-understudy.json │    compare    │ MCP server  │
  │  (today)   │   sample calls    │     (committed)     │               │ (next week) │
  └────────────┘                   └──────────┬──────────┘               └─────────────┘
                                              │ mock                  exit code 0, 1 or 2
                                              ▼
                                   ┌─────────────────────┐  stdio/HTTP   ┌─────────────┐
                                   │     local server    │ ◄───────────► │ your agent  │
                                   └─────────────────────┘               └─────────────┘
```

## Install

```bash
pip install mcp-understudy
```

It needs Python 3.11 or later and works with versions 1 (from 1.24) and 2 of the official `mcp`
SDK, so it can be installed next to `langchain-mcp-adapters`, which needs version 1.

Version 0.1.0 was called `mcp-drift-check`, with the command `mcp-drift`. Contracts recorded with it
still work: rename `mcp-drift.json` to `mcp-understudy.json`, or name the file in each command.

## Quickstart

### Record

Name the server by the command that starts it, or by its URL:

```bash
mcp-understudy record python server.py
```

```bash
mcp-understudy record --output search.drift.json https://example.com/mcp
```

Without `--output`, the contract is written to `mcp-understudy.json`. Commit it.

**Options go before the server.** Everything after the first word of a server command is passed on
to that server.

To record responses as well, list the calls to make in a [seed file](#seed-files):

```bash
mcp-understudy record --seed seed.yaml python server.py
```

```text
Recorded weather (1 tool, 2 sample calls) to mcp-understudy.json
```

### Mock

```bash
mcp-understudy mock mcp-understudy.json
```

This serves the contract over stdio. For HTTP, at `http://127.0.0.1:8000/mcp`:

```bash
mcp-understudy mock mcp-understudy.json --transport http --port 8000
```

- A call that was recorded gets the recorded response. The order of arguments does not matter.
- Any other valid call gets a made-up response that fits the tool's output schema. It has
  `"mcp-understudy/synthetic": true` in its `_meta`, and the mock logs it to stderr.
- A call with invalid arguments gets an error, as it would from a real server. Leaving out a
  required parameter that has a default is accepted, and logged to stderr, because many servers
  accept it too.

A made-up response can let a test pass that should not. With `--strict`, the mock makes nothing up:

```bash
mcp-understudy mock --strict mcp-understudy.json
```

A valid call that was not recorded then gets a tool error, which names the tool and asks you to add
the call to a [seed file](#seed-files) and record again. The mock logs it to stderr too.

The repository has a contract to try this with:
[`examples/weather.drift.json`](https://github.com/quant-vivek/mcp-understudy/blob/main/examples/weather.drift.json).

### Verify

```bash
mcp-understudy verify python server.py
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
| 2 | The comparison could not be made: the server is down, the contract is missing, an option is wrong, or the contract needs [another SDK version](#sdk-versions). |

#### Replaying sample calls

By default `verify` compares only what the server declares, and calls no tools. A tool can also
start to return something else behind the same declaration. To catch that, add `--replay`:

```bash
mcp-understudy verify --replay python server.py
```

**The calls really run.** This repeats every sample call in the contract against the live server,
side effects included. Use it only if each call in your [seed file](#seed-files) is safe to repeat.
Without sample calls in the contract nothing is replayed, and `verify` says so.

The results are compared by shape and not by value. Another number, a new timestamp or a longer list
is not drift.

| Severity | Changes in a result |
| --- | --- |
| **BREAKING** | A call that worked now fails, or gets no usable answer, such as a protocol error or a timeout.<br>The structured content or a field is gone.<br>A value has another JSON type. Whole numbers and decimals are the same type. |
| **WARNING** | A new field, or structured content where there was none.<br>A call that used to fail now works.<br>Other kinds of content blocks, such as an image in place of text.<br>A type (often `null`) or a missing field that the recorded output schema explicitly allows, since one sample proves little. |

- `samples[1].structuredContent.high` is the field `high` in the result of the second sample call in
  the contract: the numbers start at 0.
- The items of a list are compared as a group. A field counts as gone if all items used to have it
  and now some do not.
- Text is compared if the recorded result has no structured content, and the text is a JSON object or
  list both times.
- The report shows types and field names but no values. It does show the error message of a call that
  fails, with the longer arguments of that call cut out.

## What counts as drift

The effect of a schema change depends on its direction. Your agent *writes* the input, so it breaks
when a tool accepts less than before. It *reads* the output, so it breaks when a tool may return
more than before.

| Severity | Changes |
| --- | --- |
| **BREAKING** | **Removed:** a tool, resource, resource template, prompt, parameter, prompt argument, output field or whole output schema.<br>**Input accepts less:** a new required parameter, a parameter that became required, a required parameter that lost its default, a removed type or allowed value, a tighter limit.<br>**Output may return more:** a new type such as `null`, a new allowed value, a field that is no longer always there.<br>**Safety:** a tool that is no longer read-only, non-destructive, idempotent or closed-world.<br>**Undecidable:** a change that cannot be shown to be safe, such as an edited `pattern`. |
| **WARNING** | **Added:** a tool, resource, resource template, prompt, optional parameter, optional prompt argument, output field or output schema.<br>**Compatible schema changes:** input that accepts more, output that returns less, a changed parameter default.<br>**Required, but with a default:** a parameter that is new or became required, and has a default. Many servers accept calls without it, but some do not.<br>**Wording:** any description of a tool, parameter, resource or prompt, and the server's instructions.<br>**Other:** a changed MIME type, a tool that now *claims* to be safer, and invisible characters added to a title or other metadata. |
| **INFO** | Titles, versions, icons and other metadata, and descriptions that changed only in case, spacing or punctuation. |

Safety hints that a server leaves out get the defaults of the MCP specification, which assume the
worst. Dropping `destructiveHint: false` is therefore a breaking change.

### SDK versions

A server can offer other tools to clients that use another version of the MCP protocol, and the
installed `mcp` SDK decides which versions `mcp-understudy` can use. `verify` therefore uses the kind
of protocol that the contract was recorded over:

- A contract recorded with version 1 of the SDK can be checked with version 1 or 2.
- A contract recorded with version 2 may use the protocol of 2026-07-28, which version 1 does not
  speak. If version 1 finds nothing that would fail the check, `verify` passes. Otherwise it cannot
  tell whether the server has changed, and exits with 2.

If your team or CI uses both, record with version 1. Record with the version your agent uses if you
want the mock to offer exactly the tools that your agent would see.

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

- **The calls really run**, in this order, and again with each `verify --replay`. Leave out anything
  with side effects you do not want.
- Choose calls that always give the same answer, or the contract changes with every recording.
- Responses are saved as they are. Check them for private data before you commit the file.
- A call that the tool reports as failed is saved too, so you can test how your agent copes.
- A call that gets no usable answer, such as a protocol error or a timeout, cannot be saved. `record`
  leaves it out, says so, saves everything else and exits with 1.
- Recording again without `--seed` drops the saved responses.

## Credentials

A server that you start by command does *not* see your environment variables, apart from basics such
as `PATH` and `HOME`. Pass on what it needs by name, which keeps the value out of the command line:

```bash
mcp-understudy verify --env API_KEY npx -y some-mcp-server
```

For a remote server, use a header:

```bash
mcp-understudy verify --header "Authorization: Bearer $TOKEN" https://example.com/mcp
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
                "command": "mcp-understudy",
                "args": ["mock", "mcp-understudy.json"],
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
      - uses: quant-vivek/mcp-understudy@v0.2.1
        with:
          target: https://example.com/mcp
          strict: true
          headers: |
            Authorization: Bearer ${{ secrets.MCP_TOKEN }}
```

The step fails exactly when `verify` would, and the job summary shows the changes as a table.

| Input | Meaning |
| --- | --- |
| `target` | The server: a URL, or the command that starts it. Required. |
| `contract` | The contract file. Default: `mcp-understudy.json`. |
| `strict` | `true` to fail on warnings too. Default: `false`. |
| `replay` | `true` to also [repeat the recorded sample calls](#replaying-sample-calls). They really run, side effects included. Default: `false`. |
| `description-threshold` | See [Changed descriptions](#changed-descriptions). Default: `0`. |
| `headers` | HTTP headers for a URL, one `Name: value` per line. Take credentials from secrets: GitHub shows inputs in the log and masks only secrets. |
| `env` | Names of environment variables to pass on to a server started by command. Set their values with `env:` on the step. |
| `version` | Install this version from PyPI instead of the one that belongs to the action. It needs 0.2.0 or later. |

| Output | Meaning |
| --- | --- |
| `drifted` | `true` or `false`. Empty if the comparison could not be made. |
| `report` | Path of the [JSON report](#json-output). Empty if the comparison could not be made. |

A server started by command runs with the Python, Node.js and packages that earlier steps have set
up:

```yaml
      - uses: quant-vivek/mcp-understudy@v0.2.1
        env:
          API_KEY: ${{ secrets.API_KEY }}
        with:
          target: npx -y some-mcp-server
          env: API_KEY
```

Leave out `strict` to fail only on breaking changes. When a change is fine with you, record the
server again and commit the new contract. The diff shows reviewers what they are agreeing to.

Tests that use only `mcp-understudy mock` need no secrets, so they also work on pull requests from forks.

### JSON output

For other CI systems and scripts, `mcp-understudy verify --json` prints one JSON object in place of
the table. The exit codes stay the same, and errors still go to stderr.

```json
{
  "formatVersion": 1,
  "failed": true,
  "exitCode": 1,
  "counts": {
    "breaking": 1,
    "warning": 0,
    "info": 0
  },
  "changes": [
    {
      "severity": "breaking",
      "kind": "schema",
      "subject": "tool",
      "name": "get_forecast",
      "path": "outputSchema.high",
      "message": "may now also return null",
      "before": "number",
      "after": "number | null",
      "drift": null
    }
  ]
}
```

`drift` is the score of a changed description. Later releases may add fields and kinds of change
without raising `formatVersion`. Everything outside visible ASCII is written as `\u` escapes, so
that text from the server cannot control a terminal or a CI log. Once parsed, it is the original
text again, so escape it before you print it.

## Use as a library

```python
import asyncio
from pathlib import Path

from mcp_understudy import diff_contracts, load_contract
from mcp_understudy.recorder import StdioTarget, record_contract


async def main() -> None:
    baseline = load_contract(Path("mcp-understudy.json"))
    current = await record_contract(
        StdioTarget("python", ["server.py"]),
        protocol_version=baseline.server.protocol_version,  # See "SDK versions".
    )
    report = diff_contracts(baseline, current)
    for change in report.changes:
        print(change.severity, change.name, change.path, change.message)
    raise SystemExit(report.exit_code(strict=True))


asyncio.run(main())
```

To repeat the sample calls as well, use `replay_contract` from `mcp_understudy.recorder` and
`diff_replay` from `mcp_understudy.replay`.

`mcp_understudy.mocker` has `serve_stdio`, `serve_http` and `create_http_app`, which returns an ASGI app.
Each accepts `strict=True`.

## Limits

- Without `--replay`, `verify` compares only what the server *declares*. It does not notice a tool
  that behaves differently behind the same declaration.
- `--replay` sees only the calls you recorded, and only the shape of their results. It does not
  notice wrong values, reworded text, or a changed item in a list that is empty in either result.
- With `--replay`, a tool that returns an object keyed by changing values, such as ids, is reported
  as breaking unless its output schema describes the values with a schema in `additionalProperties`
  (`true` is not enough). The keys appear in the report either way.
- Contracts do not hold the contents of resources or the messages of prompts. The mock returns
  marked placeholders for those, or an error with `--strict`.
- The mock cannot make up text that matches a `pattern`. It returns an error that asks you to record
  a sample call.
- When a schema is too unusual or complex to compare in detail, a change to it is reported as
  breaking. False alarms are possible there; the aim is not to miss a break.
- MCP safety hints are claims made by the server. `mcp-understudy` tells you when they change, not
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

1. Set `__version__` in `src/mcp_understudy/__init__.py` and merge that to `main`.
2. Publish a GitHub release with a new tag for that version, such as `v0.1.0`.

The [release workflow](https://github.com/quant-vivek/mcp-understudy/blob/main/.github/workflows/release.yml)
then runs CI, checks that the tag matches the version, and uploads the package to PyPI.

## License

[MIT](https://github.com/quant-vivek/mcp-understudy/blob/main/LICENSE)
