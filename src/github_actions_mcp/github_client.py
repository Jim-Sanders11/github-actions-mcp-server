"""Async GitHub REST API client for the GitHub Actions MCP server.

The client is intentionally small and focused on the read-only Actions
endpoints needed by the MCP tools. It handles authentication via the
``GITHUB_TOKEN`` environment variable, primary/secondary rate limiting,
and decodes raw API responses into typed dataclasses.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
USER_AGENT = "github-actions-mcp-server"

# Conclusions GitHub reports for completed runs/jobs that we treat as failures.
FAILURE_CONCLUSIONS = frozenset(
    {"failure", "timed_out", "startup_failure", "action_required", "stale"}
)


class GitHubError(RuntimeError):
    """Raised when the GitHub API returns an unrecoverable error."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(f"GitHub API error {status_code}: {message}")
        self.status_code = status_code
        self.message = message


class RateLimitError(GitHubError):
    """Raised when the GitHub API rate limit has been exhausted."""

    def __init__(self, reset_at: datetime | None) -> None:
        when = reset_at.isoformat() if reset_at else "unknown"
        super().__init__(403, f"rate limit exceeded; resets at {when}")
        self.reset_at = reset_at


@dataclass(slots=True, frozen=True)
class Workflow:
    """A GitHub Actions workflow definition."""

    id: int
    name: str
    path: str
    state: str
    badge_url: str = ""

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Workflow:
        return cls(
            id=int(data["id"]),
            name=str(data.get("name", "")),
            path=str(data.get("path", "")),
            state=str(data.get("state", "")),
            badge_url=str(data.get("badge_url", "")),
        )


@dataclass(slots=True, frozen=True)
class WorkflowRun:
    """A single execution of a workflow."""

    id: int
    name: str
    status: str  # queued | in_progress | completed
    conclusion: str | None  # success | failure | cancelled | ...
    workflow_id: int
    run_number: int
    event: str
    head_branch: str
    head_sha: str
    created_at: str
    updated_at: str
    html_url: str

    @property
    def is_failure(self) -> bool:
        return self.conclusion in FAILURE_CONCLUSIONS

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> WorkflowRun:
        return cls(
            id=int(data["id"]),
            name=str(data.get("name") or data.get("display_title") or ""),
            status=str(data.get("status", "")),
            conclusion=data.get("conclusion"),
            workflow_id=int(data.get("workflow_id", 0)),
            run_number=int(data.get("run_number", 0)),
            event=str(data.get("event", "")),
            head_branch=str(data.get("head_branch", "")),
            head_sha=str(data.get("head_sha", "")),
            created_at=str(data.get("created_at", "")),
            updated_at=str(data.get("updated_at", "")),
            html_url=str(data.get("html_url", "")),
        )


@dataclass(slots=True, frozen=True)
class JobStep:
    """A single step within a job."""

    name: str
    status: str
    conclusion: str | None
    number: int

    @property
    def is_failure(self) -> bool:
        return self.conclusion in FAILURE_CONCLUSIONS

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> JobStep:
        return cls(
            name=str(data.get("name", "")),
            status=str(data.get("status", "")),
            conclusion=data.get("conclusion"),
            number=int(data.get("number", 0)),
        )


@dataclass(slots=True, frozen=True)
class Job:
    """A job belonging to a workflow run."""

    id: int
    name: str
    status: str
    conclusion: str | None
    started_at: str | None
    completed_at: str | None
    html_url: str
    steps: list[JobStep] = field(default_factory=list)

    @property
    def is_failure(self) -> bool:
        return self.conclusion in FAILURE_CONCLUSIONS

    @property
    def failed_steps(self) -> list[JobStep]:
        return [s for s in self.steps if s.is_failure]

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Job:
        return cls(
            id=int(data["id"]),
            name=str(data.get("name", "")),
            status=str(data.get("status", "")),
            conclusion=data.get("conclusion"),
            started_at=data.get("started_at"),
            completed_at=data.get("completed_at"),
            html_url=str(data.get("html_url", "")),
            steps=[JobStep.from_api(s) for s in data.get("steps", []) or []],
        )


class GitHubClient:
    """Minimal async client over the GitHub Actions REST API.

    Example
    -------
    >>> async with GitHubClient() as gh:
    ...     workflows = await gh.list_workflows("octocat", "hello-world")
    """

    def __init__(
        self,
        token: str | None = None,
        *,
        base_url: str = GITHUB_API_BASE,
        client: httpx.AsyncClient | None = None,
        max_retries: int = 2,
    ) -> None:
        self._token = token if token is not None else os.environ.get("GITHUB_TOKEN")
        self._base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=httpx.Timeout(30.0))

    async def __aenter__(self) -> GitHubClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
            "User-Agent": USER_AGENT,
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        return headers

    @staticmethod
    def _parse_reset(response: httpx.Response) -> datetime | None:
        raw = response.headers.get("x-ratelimit-reset")
        if not raw:
            return None
        try:
            return datetime.fromtimestamp(int(raw))
        except (ValueError, OSError):
            return None

    async def _request(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self._base_url}{path}"
        attempt = 0
        while True:
            response = await self._client.get(url, params=params, headers=self._headers())

            if response.status_code == 200:
                return response.json()

            # Primary rate limit: remaining == 0 with a 403/429.
            remaining = response.headers.get("x-ratelimit-remaining")
            if response.status_code in (403, 429) and remaining == "0":
                raise RateLimitError(self._parse_reset(response))

            # Secondary rate limit / abuse detection: honour Retry-After.
            retry_after = response.headers.get("retry-after")
            if response.status_code in (403, 429) and retry_after and attempt < self._max_retries:
                attempt += 1
                await asyncio.sleep(min(float(retry_after), 60.0))
                continue

            # Transient server errors are retried with linear backoff.
            if response.status_code >= 500 and attempt < self._max_retries:
                attempt += 1
                await asyncio.sleep(attempt)
                continue

            message = self._extract_message(response)
            raise GitHubError(response.status_code, message)

    @staticmethod
    def _extract_message(response: httpx.Response) -> str:
        try:
            body = response.json()
        except ValueError:
            return response.text or response.reason_phrase
        if isinstance(body, dict):
            return str(body.get("message", response.reason_phrase))
        return response.reason_phrase

    # -- Public API ---------------------------------------------------------

    async def list_workflows(self, owner: str, repo: str) -> list[Workflow]:
        data = await self._request(f"/repos/{owner}/{repo}/actions/workflows")
        return [Workflow.from_api(w) for w in data.get("workflows", [])]

    async def list_workflow_runs(
        self, owner: str, repo: str, *, limit: int = 10
    ) -> list[WorkflowRun]:
        per_page = max(1, min(limit, 100))
        data = await self._request(
            f"/repos/{owner}/{repo}/actions/runs",
            params={"per_page": per_page},
        )
        runs = [WorkflowRun.from_api(r) for r in data.get("workflow_runs", [])]
        return runs[:limit]

    async def get_run(self, owner: str, repo: str, run_id: int) -> WorkflowRun:
        data = await self._request(f"/repos/{owner}/{repo}/actions/runs/{run_id}")
        return WorkflowRun.from_api(data)

    async def list_run_jobs(self, owner: str, repo: str, run_id: int) -> list[Job]:
        data = await self._request(
            f"/repos/{owner}/{repo}/actions/runs/{run_id}/jobs",
            params={"per_page": 100},
        )
        return [Job.from_api(j) for j in data.get("jobs", [])]
