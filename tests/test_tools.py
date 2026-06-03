"""Offline unit tests for the GitHub Actions MCP tools.

These tests exercise the tool implementations against an in-memory fake
GitHub client, so they run fully offline with no network access and no
``GITHUB_TOKEN`` required.
"""

from __future__ import annotations

import pytest

from github_actions_mcp import tools
from github_actions_mcp.github_client import Job, JobStep, Workflow, WorkflowRun


class FakeGitHubClient:
    """A stand-in for ``GitHubClient`` returning canned dataclasses."""

    def __init__(
        self,
        *,
        workflows: list[Workflow] | None = None,
        runs: list[WorkflowRun] | None = None,
        jobs: list[Job] | None = None,
    ) -> None:
        self._workflows = workflows or []
        self._runs = runs or []
        self._jobs = jobs or []

    async def list_workflows(self, owner: str, repo: str) -> list[Workflow]:
        return self._workflows

    async def list_workflow_runs(
        self, owner: str, repo: str, *, limit: int = 10
    ) -> list[WorkflowRun]:
        return self._runs[:limit]

    async def get_run(self, owner: str, repo: str, run_id: int) -> WorkflowRun:
        for run in self._runs:
            if run.id == run_id:
                return run
        raise AssertionError(f"run {run_id} not found in fake")

    async def list_run_jobs(self, owner: str, repo: str, run_id: int) -> list[Job]:
        return self._jobs


def _run(run_id: int = 1, *, status: str = "completed", conclusion: str | None = "success") -> WorkflowRun:
    return WorkflowRun(
        id=run_id,
        name="CI",
        status=status,
        conclusion=conclusion,
        workflow_id=42,
        run_number=7,
        event="push",
        head_branch="main",
        head_sha="abcdef1234567890",
        created_at="2026-05-29T10:00:00Z",
        updated_at="2026-05-29T10:05:00Z",
        html_url="https://github.com/octocat/hello/actions/runs/1",
    )


def _failing_job() -> Job:
    return Job(
        id=100,
        name="build (3.11)",
        status="completed",
        conclusion="failure",
        started_at="2026-05-29T10:00:00Z",
        completed_at="2026-05-29T10:03:00Z",
        html_url="https://github.com/octocat/hello/runs/100",
        steps=[
            JobStep(name="Checkout", status="completed", conclusion="success", number=1),
            JobStep(name="Run tests", status="completed", conclusion="failure", number=2),
        ],
    )


def _passing_job() -> Job:
    return Job(
        id=101,
        name="lint",
        status="completed",
        conclusion="success",
        started_at="2026-05-29T10:00:00Z",
        completed_at="2026-05-29T10:01:00Z",
        html_url="https://github.com/octocat/hello/runs/101",
        steps=[JobStep(name="Ruff", status="completed", conclusion="success", number=1)],
    )


@pytest.mark.asyncio
async def test_list_workflows_returns_metadata() -> None:
    client = FakeGitHubClient(
        workflows=[
            Workflow(id=1, name="CI", path=".github/workflows/ci.yml", state="active"),
            Workflow(id=2, name="Release", path=".github/workflows/release.yml", state="active"),
        ]
    )

    result = await tools.list_workflows(client, "octocat", "hello")

    assert result["repository"] == "octocat/hello"
    assert result["count"] == 2
    assert result["workflows"][0]["name"] == "CI"
    assert result["workflows"][1]["path"] == ".github/workflows/release.yml"


@pytest.mark.asyncio
async def test_get_run_status_respects_limit() -> None:
    runs = [_run(run_id=i) for i in range(5)]
    client = FakeGitHubClient(runs=runs)

    result = await tools.get_run_status(client, "octocat", "hello", limit=2)

    assert result["count"] == 2
    assert result["runs"][0]["commit"] == "abcdef12"
    assert result["runs"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_get_run_status_rejects_bad_limit() -> None:
    client = FakeGitHubClient(runs=[_run()])
    with pytest.raises(ValueError):
        await tools.get_run_status(client, "octocat", "hello", limit=0)


@pytest.mark.asyncio
async def test_get_failing_jobs_filters_to_failures() -> None:
    client = FakeGitHubClient(jobs=[_passing_job(), _failing_job()])

    result = await tools.get_failing_jobs(client, "octocat", "hello", run_id=1)

    assert result["total_jobs"] == 2
    assert result["failing_jobs_count"] == 1
    failing = result["failing_jobs"][0]
    assert failing["name"] == "build (3.11)"
    assert [s["name"] for s in failing["failed_steps"]] == ["Run tests"]


@pytest.mark.asyncio
async def test_get_run_logs_summary_describes_failure() -> None:
    client = FakeGitHubClient(
        runs=[_run(run_id=1, conclusion="failure")],
        jobs=[_passing_job(), _failing_job()],
    )

    result = await tools.get_run_logs_summary(client, "octocat", "hello", run_id=1)

    assert result["is_failure"] is True
    assert result["failing_jobs_count"] == 1
    assert "concluded with 'failure'" in result["summary"]
    assert "Run tests" in result["summary"]


@pytest.mark.asyncio
async def test_get_run_logs_summary_handles_success() -> None:
    client = FakeGitHubClient(runs=[_run(run_id=1)], jobs=[_passing_job()])

    result = await tools.get_run_logs_summary(client, "octocat", "hello", run_id=1)

    assert result["is_failure"] is False
    assert result["failing_jobs_count"] == 0
    assert "success" in result["summary"]


def test_workflow_run_failure_detection() -> None:
    assert _run(conclusion="failure").is_failure is True
    assert _run(conclusion="timed_out").is_failure is True
    assert _run(conclusion="success").is_failure is False
    assert _run(conclusion=None, status="in_progress").is_failure is False
