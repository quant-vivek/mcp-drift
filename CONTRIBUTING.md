# Contributing

Bug reports, false alarms, missed breaks and pull requests are all welcome. For a larger change,
open an issue first, so that we can agree on it before you write the code.

Report security problems privately, as described in the [security policy](SECURITY.md).

## Setup

You need [uv](https://docs.astral.sh/uv/) and Python 3.11 or later.

`mcp-understudy` supports versions 1 and 2 of the `mcp` SDK, and every change has to work with both.
They cannot be installed together, so make one environment for each.

Version 2:

```bash
uv venv .venv
source .venv/bin/activate
uv pip install --editable . --group dev "mcp>=2"
```

Version 1:

```bash
uv venv .venv-mcp1
source .venv-mcp1/bin/activate
uv pip install --editable . --group dev "mcp<2"
```

On Windows, activate with `.venv\Scripts\activate` or `.venv-mcp1\Scripts\activate` instead.

## Checks

Run these in both environments before you open a pull request:

```bash
ruff check .
ruff format --check .
mypy
pytest
```

`ruff format .` fixes the formatting. `mcp-understudy --version` shows which version of the SDK the
active environment has.

[CI](.github/workflows/ci.yml) runs the same checks with both versions of the SDK, and the tests on
each supported Python version. It also tests with the oldest supported dependencies and with
LangGraph, builds the package, and runs the GitHub Action.

## Rules for changes

- **A change that cannot be shown to be safe is breaking.** A false alarm costs somebody a look at
  the report. A missed break costs them a broken agent. The README lists
  [what counts as drift](README.md#what-counts-as-drift).
- **A fix needs a test that failed before it.** Run the new test without your fix to make sure.
- The version ranges of the dependencies are wide on purpose, so that the package can be installed
  next to other people's agents. Narrow one only if something does not work without it.
- If users will notice the change, add a line under "Unreleased" in the [changelog](CHANGELOG.md),
  and update the README if it describes what you changed.

## Reporting a false alarm or a missed break

A false alarm is a change that `verify` grades as more serious than it is. A missed break is one
that it grades too low or does not report.

Open a
[grading issue](https://github.com/quant-vivek/mcp-understudy/issues/new?template=grading.yml) with
the severity you got, the one you expected, and one of these:

- **The two contract files**, one recorded before the change and one after it. Remove private data
  first, above all from recorded responses. To see whether they show the problem without the real
  server, serve the newer one with the mock:

  ```bash
  mcp-understudy verify --contract before.json mcp-understudy mock after.json
  ```

- **A minimal pair of schemas**: the smallest declaration that shows the problem, before and after.
  Say whether it is the input or the output of a tool, because the same change can be safe in one
  and breaking in the other.

For a missed break, an example of a call or a result that used to be fine and no longer is helps a
lot.
