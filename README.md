# mcp-drift-check is now mcp-understudy

This package has a new name, and gets no more updates under the old one. Please install
[`mcp-understudy`](https://pypi.org/project/mcp-understudy/) instead:

```bash
pip uninstall mcp-drift-check
```

```bash
pip install mcp-understudy
```

## What changes

| | Before | Now |
| --- | --- | --- |
| Package | `mcp-drift-check` | `mcp-understudy` |
| Command | `mcp-drift` | `mcp-understudy` |
| Import | `mcp_drift` | `mcp_understudy` |
| Default contract file | `mcp-drift.json` | `mcp-understudy.json` |
| Marker on made-up responses | `mcp-drift/synthetic` | `mcp-understudy/synthetic` |

Contracts that you recorded still work. Rename `mcp-drift.json` to `mcp-understudy.json`, or pass the
name of the file.

The new package also has a strict mode for the mock, replay of recorded calls, JSON output and a
GitHub Action. See [its README](https://github.com/quant-vivek/mcp-understudy#readme).

## This version

Version 0.1.1 works exactly like 0.1.0, and prints a reminder of the new name to stderr.
