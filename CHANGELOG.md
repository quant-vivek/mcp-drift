# Changelog

The notable changes in each release. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Dates are in UTC.

## [Unreleased]

## [0.2.1] - 2027-01-01

Fixes for four problems that came up when running 0.2.0 against nine public MCP servers. Contracts
recorded with earlier versions still work.

### Added

- `record_contract` has two new optional arguments, `protocol_version` and `on_failed_call`.

### Changed

- `record` leaves out a sample call that gets no usable answer, such as a protocol error or a
  timeout. It saves the rest, lists what is missing and exits with 1. Before, it saved nothing and
  exited with 2.
- A parameter that is new or became required, and has a default, is a warning and no longer
  breaking. The mock accepts calls without it. Some servers do reject such calls: use
  `verify --strict` to fail on these changes too.
- A required parameter that loses its default is breaking.

### Fixed

- `verify` no longer reports drift only because the contract was recorded with another version of
  the `mcp` SDK. It uses the kind of protocol that the contract was recorded over. If the installed
  SDK cannot speak that protocol and the check would fail, it exits with 2 and says what to do.
- Mocked resources have the MIME type that the server declares.

## [mcp-drift-check 0.1.1] - 2026-12-31

The last version under the old name. It works like 0.1.0.

### Deprecated

- The package `mcp-drift-check`, which is now `mcp-understudy`. The command prints a reminder of the
  new name to stderr.

## [0.2.0] - 2026-12-31

The first version called `mcp-understudy`.

### Added

- `mock --strict` answers calls that were not recorded with an error instead of a made-up response.
- `verify --replay` repeats the recorded calls and reports results whose shape has changed. It is
  off by default, because the calls really run.
- `verify --json` prints the result as JSON.
- A GitHub Action that runs `verify` and shows the changes as a table in the job summary.

### Changed

- New names. Contracts recorded with 0.1.0 still work: rename the file, or pass its name.

  | | Before | Now |
  | --- | --- | --- |
  | Package | `mcp-drift-check` | `mcp-understudy` |
  | Command | `mcp-drift` | `mcp-understudy` |
  | Import | `mcp_drift` | `mcp_understudy` |
  | Default contract file | `mcp-drift.json` | `mcp-understudy.json` |
  | Marker on made-up responses | `mcp-drift/synthetic` | `mcp-understudy/synthetic` |

## [0.1.0] - 2026-12-31

The first release, published as `mcp-drift-check` with the command `mcp-drift`.

### Added

- `record` saves what an MCP server declares in a JSON file: tools, schemas, safety hints,
  descriptions, resources and prompts. It can also save the responses to chosen tool calls.
- `verify` compares the live server with that file and fails when a change can break an agent.
- `mock` serves the file as a local MCP server, so agent tests run offline and without API keys.
- Support for stdio, Streamable HTTP and SSE, for versions 1 (from 1.24) and 2 of the `mcp` SDK, and
  for Python 3.11 and later.

[Unreleased]: https://github.com/quant-vivek/mcp-understudy/compare/v0.2.1...main
[0.2.1]: https://github.com/quant-vivek/mcp-understudy/releases/tag/v0.2.1
[mcp-drift-check 0.1.1]: https://github.com/quant-vivek/mcp-understudy/releases/tag/mcp-drift-check-v0.1.1
[0.2.0]: https://github.com/quant-vivek/mcp-understudy/releases/tag/v0.2.0
[0.1.0]: https://github.com/quant-vivek/mcp-understudy/releases/tag/v0.1.0
