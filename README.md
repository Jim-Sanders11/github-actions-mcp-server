# GitHub Actions MCP Server

> A [Model Context Protocol](https://modelcontextprotocol.io) server that exposes
> GitHub Actions CI data as tools to an LLM, so you can triage broken builds in
> plain English.

[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-compatible-6E40C9.svg)](https://modelcontextprotocol.io)

---

## What is this?

`github-actions-mcp-server` is a small, async Python MCP server that connects an
LLM client (such as **Claude Desktop**) to the [GitHub Actions REST API](https://docs.github.com/en/rest/actions).
Once registered, you can ask your assistant questions like:

> *"Why is CI red on `acme/widgets`? Look at the last failing run and tell me which
> step broke."*

…and the model will call the server's tools to list workflows, inspect recent run
statuses, find the failing jobs, and summarise the failure — without you opening a
single browser tab.

## Why MCP matters

The **Model Context Protocol** is an open standard (originated by Anthropic) for
connecting LLMs to external tools and data sources through a uniform interface.
Instead of every application inventing its own bespoke "function calling" glue, an
MCP server advertises a typed set of tools over a standard transport (stdio or
HTTP/SSE). Any MCP-compatible client can then discover and call those tools.

That decoupling is the point: this server knows nothing about *which* model is
calling it, and the model knows nothing about the GitHub API — they meet in the
middle at the protocol. The same pattern underpins production MCP servers such as
[`SolaceLabs/solace-platform-mcp`](https://github.com/SolaceLabs/solace-platform-mcp),
which exposes Solace event-broker telemetry to LLMs.

## Tools

| Tool | Description | Arguments |
| --- | --- | --- |
| `list_workflows` | List the CI workflows defined in a repository. | `owner`, `repo` |
| `get_run_status` | Status (`success` / `failure` / `in_progress`) of the most recent workflow runs. | `owner`, `repo`, `limit` *(optional, default 10)* |
| `get_failing_jobs` | The jobs and failed steps within a given workflow run. | `owner`, `repo`, `run_id` |
| `get_run_logs_summary` | A human-readable digest of why a run failed (run metadata + failing jobs/steps). | `owner`, `repo`, `run_id` |

All tools return structured JSON, so the model gets clean, predictable data to
reason over.

## Installation

Requires **Python 3.10+**.

```bash
# Clone and install (editable, with dev extras)
git clone https://github.com/Jim-Sanders11/github-actions-mcp-server.git
cd github-actions-mcp-server
pip install -e ".[dev]"
```

Or install the runtime package on its own:

```bash
pip install github-actions-mcp-server
```

This exposes a console script:

```bash
github-actions-mcp-server
```

### Authentication

The server reads a GitHub token from the `GITHUB_TOKEN` environment variable.
A [fine-grained personal access token](https://github.com/settings/tokens) with
**read-only `Actions`** access is sufficient. Without a token the server still
works against public repositories, but you'll hit GitHub's low unauthenticated
rate limit (60 requests/hour) quickly.

```bash
export GITHUB_TOKEN="ghp_xxxxxxxxxxxxxxxxxxxx"
```

## Claude Desktop integration

Add the server to your `claude_desktop_config.json`:

- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`

```json
{
  "mcpServers": {
    "github-actions": {
      "command": "github-actions-mcp-server",
      "env": {
        "GITHUB_TOKEN": "ghp_xxxxxxxxxxxxxxxxxxxx"
      }
    }
  }
}
```

If you prefer to run from a checkout without installing the console script, point
Claude at the module instead:

```json
{
  "mcpServers": {
    "github-actions": {
      "command": "python",
      "args": ["-m", "github_actions_mcp.server"],
      "env": {
        "GITHUB_TOKEN": "ghp_xxxxxxxxxxxxxxxxxxxx"
      }
    }
  }
}
```

Restart Claude Desktop. The four tools above will appear under the 🔌 (tools) menu.

## Example tool calls

Once connected, an LLM might issue these calls. The arguments and (abbreviated)
responses look like this:

**`list_workflows`**

```json
{ "owner": "octocat", "repo": "hello-world" }
```

```json
{
  "repository": "octocat/hello-world",
  "count": 2,
  "workflows": [
    { "id": 161335, "name": "CI", "path": ".github/workflows/ci.yml", "state": "active" },
    { "id": 161340, "name": "Release", "path": ".github/workflows/release.yml", "state": "active" }
  ]
}
```

**`get_run_status`**

```json
{ "owner": "octocat", "repo": "hello-world", "limit": 3 }
```

```json
{
  "repository": "octocat/hello-world",
  "count": 3,
  "runs": [
    { "run_id": 982, "name": "CI", "status": "completed", "conclusion": "failure",
      "run_number": 412, "branch": "main", "commit": "abcdef12",
      "url": "https://github.com/octocat/hello-world/actions/runs/982" }
  ]
}
```

**`get_run_logs_summary`**

```json
{ "owner": "octocat", "repo": "hello-world", "run_id": 982 }
```

```json
{
  "repository": "octocat/hello-world",
  "is_failure": true,
  "failing_jobs_count": 1,
  "summary": "Run #412 (CI) on branch 'main' concluded with 'failure'. Job 'build (3.11)' failed at: Run tests.",
  "failing_jobs": [
    { "job_id": 100, "name": "build (3.11)", "conclusion": "failure",
      "failed_steps": [{ "number": 2, "name": "Run tests", "conclusion": "failure" }] }
  ]
}
```

## Development

```bash
# Install dev dependencies
pip install -e ".[dev]"

# Run the offline unit tests (no network, no token required)
pytest

# Lint and type-check
ruff check .
mypy src
```

### Project layout

```
github-actions-mcp-server/
├── pyproject.toml
├── README.md
├── LICENSE
├── src/
│   └── github_actions_mcp/
│       ├── __init__.py
│       ├── server.py          # MCP server + stdio transport
│       ├── github_client.py   # async httpx client + typed dataclasses
│       └── tools.py           # tool implementations
└── tests/
    └── test_tools.py          # offline tests with a mocked client
```

### Design notes

- **Transport:** stdio, the default for desktop MCP clients.
- **HTTP:** [`httpx`](https://www.python-httpx.org) async client with retry/backoff
  for transient 5xx errors and explicit handling of GitHub's primary and secondary
  rate limits (`X-RateLimit-Remaining`, `Retry-After`).
- **Typing:** responses are decoded into frozen `dataclass` objects (`Workflow`,
  `WorkflowRun`, `Job`, `JobStep`) so the tool layer never touches raw dicts.
- **Testability:** tools depend only on a small client interface, so the test suite
  swaps in an in-memory fake and runs fully offline.

## License

Licensed under the [Apache License 2.0](LICENSE).
