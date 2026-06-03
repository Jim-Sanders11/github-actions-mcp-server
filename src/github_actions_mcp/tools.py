"""Tool implementations for the GitHub Actions MCP server.

Each function takes a :class:`~github_actions_mcp.github_client.GitHubClient`
and the tool arguments, and returns a JSON-serialisable ``dict`` that is
returned to the LLM. Keeping the business logic here (rather than in the
transport layer) makes the tools trivially unit-testable with a mocked
client.
"""

from __future__ import annotations

from typing import Any

from .github_client import FAILURE_CONCLUSIONS, GitHubClient, Job, WorkflowRun


def _run_summary(run: WorkflowRun) -> dict[str, Any]:
    """Compact, LLM-friendly representation of a workflow run."""
    return {
        "run_id": run.id,
        "name": run.name,
        "status": run.status,
        "conclusion": run.conclusion,
        "run_number": run.run_number,
        "event": run.event,
        "branch": run.head_branch,
        "commit": run.head_sha[:8],
        "created_at": run.created_at,
        "url": run.html_url,
    }


async def list_workflows(client: GitHubClient, owner: str, repo: str) -> dict[str, Any]:
    """List the CI workflows defined in a repository."""
    workflows = await client.list_workflows(owner, repo)
    return {
        "repository": f"{owner}/{repo}",
        "count": len(workflows),
        "workflows": [
            {
                "id": wf.id,
                "name": wf.name,
                "path": wf.path,
                "state": wf.state,
            }
            for wf in workflows
        ],
    }


async def get_run_status(
    client: GitHubClient, owner: str, repo: str, limit: int = 10
) -> dict[str, Any]:
    """Return the status of the most recent workflow runs.

    Each run reports its ``status`` (``queued``/``in_progress``/``completed``)
    and, for completed runs, a ``conclusion`` (``success``/``failure``/...).
    """
    if limit < 1:
        raise ValueError("limit must be >= 1")

    runs = await client.list_workflow_runs(owner, repo, limit=limit)
    return {
        "repository": f"{owner}/{repo}",
        "count": len(runs),
        "runs": [_run_summary(run) for run in runs],
    }


def _failed_job_payload(job: Job) -> dict[str, Any]:
    return {
        "job_id": job.id,
        "name": job.name,
        "conclusion": job.conclusion,
        "url": job.html_url,
        "started_at": job.started_at,
        "completed_at": job.completed_at,
        "failed_steps": [
            {"number": step.number, "name": step.name, "conclusion": step.conclusion}
            for step in job.failed_steps
        ],
    }


async def get_failing_jobs(
    client: GitHubClient, owner: str, repo: str, run_id: int
) -> dict[str, Any]:
    """List the jobs that failed within a given workflow run, with failed steps."""
    jobs = await client.list_run_jobs(owner, repo, run_id)
    failing = [job for job in jobs if job.is_failure]
    return {
        "repository": f"{owner}/{repo}",
        "run_id": run_id,
        "total_jobs": len(jobs),
        "failing_jobs_count": len(failing),
        "failing_jobs": [_failed_job_payload(job) for job in failing],
    }


async def get_run_logs_summary(
    client: GitHubClient, owner: str, repo: str, run_id: int
) -> dict[str, Any]:
    """Produce a human-readable summary of why a run failed.

    Combines the run metadata with its failing jobs and steps into a single
    digest an LLM can use to explain the failure or suggest a fix, without
    downloading the (potentially very large) raw log archive.
    """
    run = await client.get_run(owner, repo, run_id)
    jobs = await client.list_run_jobs(owner, repo, run_id)
    failing = [job for job in jobs if job.is_failure]

    lines: list[str] = []
    if run.conclusion in FAILURE_CONCLUSIONS:
        lines.append(
            f"Run #{run.run_number} ({run.name}) on branch '{run.head_branch}' "
            f"concluded with '{run.conclusion}'."
        )
    elif run.status != "completed":
        lines.append(f"Run #{run.run_number} ({run.name}) is currently '{run.status}'.")
    else:
        lines.append(
            f"Run #{run.run_number} ({run.name}) concluded with '{run.conclusion}'."
        )

    for job in failing:
        step_names = ", ".join(step.name for step in job.failed_steps) or "no specific step"
        lines.append(f"Job '{job.name}' failed at: {step_names}.")

    return {
        "repository": f"{owner}/{repo}",
        "run": _run_summary(run),
        "is_failure": run.is_failure,
        "failing_jobs_count": len(failing),
        "summary": " ".join(lines),
        "failing_jobs": [_failed_job_payload(job) for job in failing],
    }
