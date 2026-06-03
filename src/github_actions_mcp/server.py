"""MCP server entry point for the GitHub Actions MCP server.

Exposes GitHub Actions CI data as MCP tools over the stdio transport so
that LLM clients (e.g. Claude Desktop) can list workflows, inspect run
statuses, and triage failures through natural language.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from . import __version__, tools
from .github_client import GitHubClient, GitHubError

logger = logging.getLogger("github_actions_mcp")

SERVER_NAME = "github-actions-mcp-server"

_OWNER_REPO_PROPS = {
    "owner": {"type": "string", "description": "Repository owner (user or organisation)."},
    "repo": {"type": "string", "description": "Repository name."},
}

TOOL_DEFINITIONS: list[types.Tool] = [
    types.Tool(
        name="list_workflows",
        description="List the GitHub Actions CI workflows defined in a repository.",
        inputSchema={
            "type": "object",
            "properties": dict(_OWNER_REPO_PROPS),
            "required": ["owner", "repo"],
        },
    ),
    types.Tool(
        name="get_run_status",
        description=(
            "Get the status (success / failure / in_progress) of the most recent "
            "workflow runs for a repository."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                **_OWNER_REPO_PROPS,
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of recent runs to return (default 10).",
                    "default": 10,
                    "minimum": 1,
                    "maximum": 100,
                },
            },
            "required": ["owner", "repo"],
        },
    ),
    types.Tool(
        name="get_failing_jobs",
        description="List the jobs (and failed steps) that failed within a given workflow run.",
        inputSchema={
            "type": "object",
            "properties": {
                **_OWNER_REPO_PROPS,
                "run_id": {"type": "integer", "description": "The workflow run ID."},
            },
            "required": ["owner", "repo", "run_id"],
        },
    ),
    types.Tool(
        name="get_run_logs_summary",
        description=(
            "Summarise why a workflow run failed, combining run metadata with its "
            "failing jobs and steps into a digest suitable for explaining the failure."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                **_OWNER_REPO_PROPS,
                "run_id": {"type": "integer", "description": "The workflow run ID."},
            },
            "required": ["owner", "repo", "run_id"],
        },
    ),
]


async def _dispatch(name: str, arguments: dict[str, Any], client: GitHubClient) -> dict[str, Any]:
    """Route a tool call to its implementation."""
    if name == "list_workflows":
        return await tools.list_workflows(client, arguments["owner"], arguments["repo"])
    if name == "get_run_status":
        return await tools.get_run_status(
            client, arguments["owner"], arguments["repo"], int(arguments.get("limit", 10))
        )
    if name == "get_failing_jobs":
        return await tools.get_failing_jobs(
            client, arguments["owner"], arguments["repo"], int(arguments["run_id"])
        )
    if name == "get_run_logs_summary":
        return await tools.get_run_logs_summary(
            client, arguments["owner"], arguments["repo"], int(arguments["run_id"])
        )
    raise ValueError(f"Unknown tool: {name}")


def build_server(client: GitHubClient) -> Server:
    """Construct the MCP :class:`Server` wired to a GitHub client."""
    server: Server = Server(SERVER_NAME, version=__version__)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return TOOL_DEFINITIONS

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
        try:
            result = await _dispatch(name, arguments or {}, client)
            payload = json.dumps(result, indent=2)
        except (GitHubError, ValueError, KeyError) as exc:
            logger.warning("Tool %s failed: %s", name, exc)
            payload = json.dumps({"error": str(exc), "tool": name})
        return [types.TextContent(type="text", text=payload)]

    return server


async def run() -> None:
    """Run the MCP server over stdio until the client disconnects."""
    logging.basicConfig(level=logging.INFO)
    client = GitHubClient()
    server = build_server(client)
    try:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )
    finally:
        await client.aclose()


def main() -> None:
    """Console-script entry point."""
    asyncio.run(run())


if __name__ == "__main__":
    main()
