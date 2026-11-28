# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
import re

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request, build_job_url_path


@mcp.tool()
def list_jobs(
    offset: int = 0,
    limit: int = 50,
    folder_path: str | None = None,
    recursive: bool = False,
) -> str:
    """List Jenkins jobs with server-side pagination.

    Note: recursive=True fetches all jobs across all folders before paginating, which can be slow on large instances. Prefer using folder_path to browse specific folders, or the default non-recursive mode which is paginated server-side.

    Args:
        offset: Starting index for pagination (default 0)
        limit: Maximum number of jobs to return (default 50)
        folder_path: Optional folder path to list jobs from a specific folder
        recursive: Fetches all jobs across all folders. Can be slow on large instances — prefer folder_path when possible.
    """
    if recursive:
        client = get_jenkins_client()
        all_jobs = client.get_all_jobs()
        page = all_jobs[offset : offset + limit]
        items = [
            {
                "name": job.get("name", ""),
                "url": job.get("url", ""),
                "color": job.get("color", ""),
                "fullname": job.get("fullname", ""),
            }
            for job in page
        ]
        return json.dumps({
            "items": items,
            "offset": offset,
            "limit": limit,
            "total": len(all_jobs),
            "has_more": offset + limit < len(all_jobs),
        })

    path = build_job_url_path(folder_path) if folder_path else ""
    return json.dumps(
        paginated_request(
            path=path,
            list_field="jobs",
            tree_fields="name,url,color,fullName",
            offset=offset,
            limit=limit,
        )
    )


@mcp.tool()
def get_job_info(job_name: str) -> str:
    """Get full details for a Jenkins job including status, health, and build history."""
    client = get_jenkins_client()
    return json.dumps(client.get_job_info(job_name))


@mcp.tool()
def get_job_config(job_name: str) -> str:
    """Get the XML configuration of a Jenkins job."""
    client = get_jenkins_client()
    return client.get_job_config(job_name)


@mcp.tool()
def create_job(job_name: str, config_xml: str) -> str:
    """Create a new Jenkins job from an XML configuration string."""
    client = get_jenkins_client()
    client.create_job(job_name, config_xml)
    return json.dumps({"result": True})


@mcp.tool()
def reconfig_job(job_name: str, config_xml: str) -> str:
    """Update the XML configuration of an existing Jenkins job."""
    client = get_jenkins_client()
    client.reconfig_job(job_name, config_xml)
    return json.dumps({"result": True})


@mcp.tool()
def copy_job(from_name: str, to_name: str) -> str:
    """Copy a Jenkins job to a new name."""
    client = get_jenkins_client()
    client.copy_job(from_name, to_name)
    return json.dumps({"result": True})


@mcp.tool()
def rename_job(from_name: str, to_name: str) -> str:
    """Rename an existing Jenkins job."""
    client = get_jenkins_client()
    client.rename_job(from_name, to_name)
    return json.dumps({"result": True})


@mcp.tool()
def delete_job(job_name: str) -> str:
    """Permanently delete a Jenkins job."""
    client = get_jenkins_client()
    client.delete_job(job_name)
    return json.dumps({"result": True})


@mcp.tool()
def enable_job(job_name: str) -> str:
    """Enable a disabled Jenkins job."""
    client = get_jenkins_client()
    client.enable_job(job_name)
    return json.dumps({"result": True})


@mcp.tool()
def disable_job(job_name: str) -> str:
    """Disable a Jenkins job, preventing builds from running."""
    client = get_jenkins_client()
    client.disable_job(job_name)
    return json.dumps({"result": True})


@mcp.tool()
def job_exists(job_name: str) -> str:
    """Check whether a Jenkins job exists."""
    client = get_jenkins_client()
    return json.dumps({"exists": client.job_exists(job_name)})


@mcp.tool()
def create_folder(folder_name: str) -> str:
    """Create a new folder in Jenkins for organizing jobs."""
    client = get_jenkins_client()
    client.create_folder(folder_name)
    return json.dumps({"result": True})


@mcp.tool()
def set_next_build_number(job_name: str, number: int) -> str:
    """Set the next build number for a Jenkins job."""
    client = get_jenkins_client()
    client.set_next_build_number(job_name, number)
    return json.dumps({"result": True})


@mcp.tool()
def search_jobs(
    pattern: str,
    offset: int = 0,
    limit: int = 50,
) -> str:
    """Search for Jenkins jobs by regex pattern on job name. Searches all folders at all depths. Returns matching jobs with pagination. The pattern is matched against job names using Python regex (re.search). Examples: 'deploy' matches any job containing 'deploy', '^build-' matches jobs starting with 'build-', 'release.*prod' matches 'release-to-prod' etc."""
    client = get_jenkins_client()
    all_jobs = client.get_all_jobs()
    compiled = re.compile(pattern, re.IGNORECASE)
    matches = [
        {
            "name": job.get("name", ""),
            "url": job.get("url", ""),
            "color": job.get("color", ""),
            "fullname": job.get("fullname", ""),
        }
        for job in all_jobs
        if compiled.search(job.get("name", ""))
    ]
    page = matches[offset : offset + limit]
    return json.dumps({
        "items": page,
        "offset": offset,
        "limit": limit,
        "total_matches": len(matches),
        "has_more": offset + limit < len(matches),
    })
