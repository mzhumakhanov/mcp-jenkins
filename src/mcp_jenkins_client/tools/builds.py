# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import base64
import json
import re
import threading
import time
from contextlib import closing

import requests as req_lib

from mcp_jenkins_client import log_search
from mcp_jenkins_client.build_ref import resolve_build_number, with_build_number
from mcp_jenkins_client.log_lines import utf8_boundary
from mcp_jenkins_client.log_text import log_chunks
from mcp_jenkins_client.server import tool, get_jenkins_client, report_progress, serves_many_users
from mcp_jenkins_client.pagination import build_url, job_url

# A single tool result larger than this reliably blows the MCP client's token
# cap, which drops the whole payload. Clamp rather than emit something unusable.
CONSOLE_MAX_BYTES = 100_000
WAIT_MAX_SECONDS = 3600
FAILED_STATUSES = ("FAILED", "UNSTABLE", "ABORTED")


@tool()
def list_builds(
    job_name: str, offset: int = 0, limit: int = 50, include_parameters: bool = False
) -> str:
    """List builds for a Jenkins job with pagination. Start with a small limit (10-20) and paginate as needed — long-lived jobs may have thousands of builds.

    include_parameters=True also returns each build's result and its build
    parameters as {name: value} — use it to find a known-good build's settings.
    """
    client = get_jenkins_client()
    if include_parameters:
        response = client.jenkins_request(
            req_lib.Request(
                "GET",
                job_url(job_name, "api/json"),
                params={"tree": "builds[number,url,result,actions[parameters[name,value]]]"},
            )
        )
        all_builds = json.loads(response.text).get("builds", [])
    else:
        all_builds = client.get_job_info(job_name).get("builds", [])
    page = all_builds[offset : offset + limit]
    items = []
    for b in page:
        item = {"number": b.get("number"), "url": b.get("url", "")}
        if include_parameters:
            item["result"] = b.get("result")
            item["parameters"] = {
                p.get("name"): p.get("value")
                for action in b.get("actions") or []
                for p in (action or {}).get("parameters") or []
            }
        items.append(item)
    return json.dumps({
        "items": items,
        "offset": offset,
        "limit": limit,
        "total": len(all_builds),
        "has_more": offset + limit < len(all_builds),
    })


def _job_kind_info(client, job_name: str) -> dict:
    """The job's ``_class`` and property classes — enough to pick a trigger endpoint.

    Tree-scoped on purpose: ``get_job_info()`` pulls the entire job object —
    including its whole builds array — to read one property, and this runs on
    every unparameterized build_job call.
    """
    try:
        response = client.jenkins_request(
            req_lib.Request(
                "GET",
                job_url(job_name, "api/json"),
                params={"tree": "_class,property[_class]"},
            )
        )
        return json.loads(response.text)
    except Exception:
        return {}


def _is_parameterized(info: dict) -> bool:
    return any(
        "ParametersDefinitionProperty" in str(prop.get("_class", ""))
        for prop in info.get("property") or []
    )


def _is_multibranch(info: dict) -> bool:
    # WorkflowMultiBranchProject, and OrganizationFolder (GitLab group, GitHub org).
    return any(k in str(info.get("_class", "")) for k in ("MultiBranchProject", "OrganizationFolder"))


def _do_not_follow_redirect(response, *args, **kwargs):
    # requests follows a 3xx only when it carries a Location header.
    response.headers.pop("Location", None)


def _scan_multibranch(client, job_name: str) -> None:
    """Start branch indexing. Jenkins answers 302 to the folder's HTML page.

    That page is not followed: behind an auth proxy it can answer 401 even with
    valid credentials, which turned a scan that had already started into an error.
    """
    client.jenkins_request(
        req_lib.Request(
            "POST",
            job_url(job_name, "build"),
            params={"delay": "0"},
            hooks={"response": _do_not_follow_redirect},
        )
    )


def _build_with_parameters(client, job_name: str, parameters: dict | None) -> int:
    url = job_url(job_name, "buildWithParameters")
    response = client.jenkins_request(
        req_lib.Request("POST", url, params=parameters or {})
    )
    location = response.headers.get("Location", "") or ""
    match = re.search(r"/queue/item/(\d+)", str(location))
    if not match:
        raise RuntimeError(
            f"buildWithParameters accepted but returned no queue item (Location: {location!r})"
        )
    return int(match.group(1))


@tool()
def build_job(job_name: str, parameters: dict | None = None) -> str:
    """Trigger a build for a Jenkins job. Returns the queue item ID for tracking.

    Pass the queue_id to wait_for_queue_item to get the resulting build number.

    Parameterized jobs are routed to buildWithParameters automatically, including
    when no parameters are supplied (Jenkins rejects /build with 400 for those).

    On a multibranch project (or organization folder) this starts a branch scan
    instead and returns scan_triggered=true with no queue_id: branch jobs whose
    head changed are then built. To build one branch, pass the branch job,
    e.g. "<project>/<branch>".
    """
    client = get_jenkins_client()
    info = {} if parameters else _job_kind_info(client, job_name)

    if _is_multibranch(info):
        _scan_multibranch(client, job_name)
        return json.dumps({
            "scan_triggered": True,
            "note": "branch indexing started; list_jobs on this project shows the branch jobs",
        })

    if _is_parameterized(info):
        return json.dumps({
            "queue_id": _build_with_parameters(client, job_name, None),
            "endpoint": "buildWithParameters",
            "note": "job is parameterized; Jenkins defaults were applied",
        })

    try:
        queue_id = client.build_job(job_name, parameters=parameters)
    except req_lib.HTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status != 400:
            raise
        return json.dumps({
            "queue_id": _build_with_parameters(client, job_name, parameters),
            "endpoint": "buildWithParameters",
            "note": "/build returned 400; retried via buildWithParameters",
        })
    return json.dumps({"queue_id": queue_id, "endpoint": "build"})


def _fetch_status(job_name: str, build_number: int) -> dict:
    client = get_jenkins_client()
    url = build_url(job_name, build_number, "api/json")
    req = req_lib.Request(
        "GET",
        url,
        params={
            "tree": "number,result,building,duration,estimatedDuration,"
                    "timestamp,displayName,url"
        },
    )
    return json.loads(client.jenkins_request(req).text)


@tool()
def get_build_status(job_name: str, build_number: int | str) -> str:
    """Get just the status of a build — result, building, duration, timestamp.

    Cheap alternative to get_build_info when all you need is whether the build
    finished and how it ended. Use this for polling.
    """
    build_number, timestamp = resolve_build_number(job_name, build_number)
    status = _fetch_status(job_name, build_number)
    return json.dumps(with_build_number(status, build_number, timestamp))


@tool()
def wait_for_build(
    job_name: str,
    build_number: int | str,
    timeout_seconds: int = 300,
    poll_interval_seconds: int = 10,
) -> str:
    """Block until a build finishes, then return its final status.

    Waits at most timeout_seconds (default 300, max 3600). If the build is still
    running when the timeout expires, returns the current status with
    timed_out=true — call again to keep waiting.

    build_number also accepts lastBuild, lastSuccessfulBuild, lastFailedBuild and
    lastCompletedBuild. Right after build_job, lastBuild is still the *previous*
    build — wait on the build_number returned by wait_for_queue_item instead.
    """
    build_number, timestamp = resolve_build_number(job_name, build_number)
    timeout_seconds = max(1, min(int(timeout_seconds), WAIT_MAX_SECONDS))
    poll_interval_seconds = max(2, min(int(poll_interval_seconds), 60))
    deadline = time.monotonic() + timeout_seconds

    polls = 0
    while True:
        status = with_build_number(_fetch_status(job_name, build_number), build_number, timestamp)
        polls += 1
        if not status.get("building", False):
            return json.dumps({**status, "timed_out": False, "polls": polls})

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return json.dumps({
                **status,
                "timed_out": True,
                "polls": polls,
                "note": "still building; call wait_for_build again to keep waiting",
            })
        elapsed = timeout_seconds - remaining
        report_progress(round(elapsed), timeout_seconds,
                        f"build #{build_number} still running ({round(elapsed)}s waited)")
        time.sleep(min(poll_interval_seconds, remaining))


@tool()
def get_build_info(job_name: str, build_number: int | str) -> str:
    """Get full details for a specific build including result, duration, and parameters. For just the status, prefer get_build_status."""
    build_number, timestamp = resolve_build_number(job_name, build_number)
    client = get_jenkins_client()
    info = client.get_build_info(job_name, build_number)
    return json.dumps(with_build_number(info, build_number, timestamp))


@tool()
def get_build_console_output(job_name: str, build_number: int | str, offset: int = 0, limit: int = 10000) -> str:
    """Read a byte range of a build's console log.

    Build logs reach hundreds of megabytes. To find something specific, use
    search_build_console instead of scanning with offsets — and when a pipeline
    stage failed, get_failed_stage_log is narrower still.

    offset and next_offset are byte positions in the returned text: a search
    match's byte_offset reads back exactly at its line. limit is capped at 100000
    bytes; paginate with next_offset. A page never splits a character. total_size
    is the text length known so far; has_more stays true while the build runs.
    Reading at offset N first downloads the log up to N (once; later calls read
    the local copy).
    """
    build_number, timestamp = resolve_build_number(job_name, build_number)
    offset = max(0, int(offset))
    requested = max(1, int(limit))
    limit = min(requested, CONSOLE_MAX_BYTES)

    data = bytearray()
    with log_chunks(job_name, build_number, offset, timestamp) as reader:
        for chunk in reader:
            data += chunk
            if len(data) >= limit + 4:  # enough to see the whole character at the cut
                break
        length, finished = reader.length, reader.finished
    window = bytes(data[:utf8_boundary(data, limit)])
    next_offset = offset + len(window)

    result = {
        "output": window.decode("utf-8", "replace"),
        "offset": offset,
        "next_offset": next_offset,
        "total_size": length,
        "has_more": next_offset < length or not finished,
    }
    if requested > CONSOLE_MAX_BYTES:
        result["note"] = (
            f"limit {requested} capped to {CONSOLE_MAX_BYTES} bytes; "
            "use search_build_console to locate relevant sections"
        )
    return json.dumps(with_build_number(result, build_number, timestamp))


@tool()
def search_build_console(
    job_name: str,
    build_number: int | str,
    pattern: str,
    context_lines: int = 2,
    max_matches: int = 50,
    ignore_case: bool = True,
    from_offset: int = 0,
    count_all: bool = False,
) -> str:
    """Search a build's console log with a regex and return matching lines with context.

    Works on multi-hundred-MB logs that are impractical to page through with
    get_build_console_output. Each match reports its line number and byte_offset;
    get_build_console_output(offset=byte_offset) reads back exactly at that line.
    The log is downloaded once and kept locally, so repeated searches are fast.

    Stops after max_matches matches (and their context) unless count_all=true, so
    total_matches is a lower bound unless scanned_all is true. For the next batch,
    pass next_offset as from_offset: paging that way returns every match once
    (a running build's unfinished last line may repeat).
    Prefer get_failed_stage_log when you already know a pipeline stage failed.

    Args:
        pattern: Python regex (re.search) matched per line, e.g. 'error|FAILED|Traceback'
        context_lines: Lines of context on each side of a match (0-20, default 2)
        max_matches: Maximum matches to return (1-200, default 50)
        ignore_case: Case-insensitive matching (default True)
        from_offset: Match only lines starting at or after this byte offset (default 0)
        count_all: Read the whole log for an exact total_matches (default False)
    """
    build_number, timestamp = resolve_build_number(job_name, build_number)
    result = log_search.search(
        job_name, build_number, pattern, context_lines=context_lines,
        max_matches=max_matches, ignore_case=ignore_case, from_offset=from_offset,
        count_all=count_all, timestamp=timestamp,
    )
    return json.dumps(with_build_number(result, build_number, timestamp))


@tool()
def get_build_env_vars(job_name: str, build_number: int | str) -> str:
    """Get environment variables used in a specific build."""
    build_number, timestamp = resolve_build_number(job_name, build_number)
    client = get_jenkins_client()
    env = client.get_build_env_vars(job_name, build_number)
    return json.dumps(with_build_number(env, build_number, timestamp))


@tool()
def get_build_test_report(job_name: str, build_number: int | str) -> str:
    """Get test results for a specific build including pass/fail/skip counts."""
    build_number, timestamp = resolve_build_number(job_name, build_number)
    client = get_jenkins_client()
    report = client.get_build_test_report(job_name, build_number)
    return json.dumps(with_build_number(report, build_number, timestamp))


def _strip_links(obj):
    if isinstance(obj, dict):
        return {k: _strip_links(v) for k, v in obj.items() if k != "_links"}
    if isinstance(obj, list):
        return [_strip_links(v) for v in obj]
    return obj


@tool()
def get_build_stages(job_name: str, build_number: int | str, include_links: bool = False) -> str:
    """Get pipeline stage information for a build (requires Pipeline job).

    Returns each stage's id, name, status and duration. Pass a stage id to
    get_stage_log to read only that stage's output. The wfapi _links blob is
    stripped by default because the stage id is all the log tools need.
    """
    build_number, timestamp = resolve_build_number(job_name, build_number)
    client = get_jenkins_client()
    stages = client.get_build_stages(job_name, build_number)
    stages = with_build_number(stages, build_number, timestamp)
    return json.dumps(stages if include_links else _strip_links(stages))


def _wfapi(job_name: str, build_number: int, suffix: str) -> dict:
    client = get_jenkins_client()
    response = client.jenkins_request(
        req_lib.Request("GET", build_url(job_name, build_number, suffix))
    )
    return json.loads(response.text)


def _collect_stage_log(job_name: str, build_number: int, stage_id: str):
    """Return ``(text, steps)`` for a stage.

    A stage node's own log is normally empty — Jenkins attaches output to the
    leaf step nodes — so fall back to concatenating the stage's stageFlowNodes.
    """
    node_log = _wfapi(job_name, build_number, f"execution/node/{stage_id}/wfapi/log")
    text = node_log.get("text") or ""
    if text.strip():
        return text, []

    describe = _wfapi(job_name, build_number, f"execution/node/{stage_id}/wfapi/describe")
    parts = []
    steps = []
    for node in describe.get("stageFlowNodes") or []:
        node_id = node.get("id")
        if node_id is None:
            continue
        step_log = _wfapi(job_name, build_number, f"execution/node/{node_id}/wfapi/log")
        step_text = step_log.get("text") or ""
        steps.append({
            "id": node_id,
            "name": node.get("name"),
            "status": node.get("status"),
            "bytes": len(step_text),
        })
        if step_text.strip():
            parts.append(
                f"--- step {node_id} [{node.get('status')}] {node.get('name')} ---\n{step_text}"
            )
    return "\n".join(parts), steps


@tool()
def get_stage_log(
    job_name: str,
    build_number: int | str,
    stage_id: str,
    offset: int = 0,
    limit: int = 10000,
) -> str:
    """Read the log of a single pipeline stage, identified by its wfapi stage id.

    Get stage ids from get_build_stages. This is far narrower than the whole
    build log — prefer it when you already know which stage failed. limit is
    capped at 100000 characters.
    """
    build_number, timestamp = resolve_build_number(job_name, build_number)
    offset = max(0, int(offset))
    limit = min(max(1, int(limit)), CONSOLE_MAX_BYTES)

    text, steps = _collect_stage_log(job_name, build_number, stage_id)
    window = text[offset : offset + limit]
    result = {
        "stage_id": stage_id,
        "output": window,
        "offset": offset,
        "next_offset": offset + len(window),
        "total_size": len(text),
        "has_more": offset + len(window) < len(text),
        "steps": steps,
    }
    return json.dumps(with_build_number(result, build_number, timestamp))


@tool()
def get_failed_stage_log(job_name: str, build_number: int | str, limit: int = 10000) -> str:
    """Find the first failed pipeline stage of a build and return the tail of its log.

    One call replaces the usual get_build_stages → hunt-through-console-output
    loop. Returns the *end* of the stage log, where the failure almost always is.
    limit is capped at 100000 characters.
    """
    build_number, timestamp = resolve_build_number(job_name, build_number)
    limit = min(max(1, int(limit)), CONSOLE_MAX_BYTES)
    client = get_jenkins_client()
    stages = (client.get_build_stages(job_name, build_number) or {}).get("stages") or []

    failed = next((s for s in stages if s.get("status") in FAILED_STATUSES), None)
    if failed is None:
        result = {
            "failed_stage": None,
            "stages": [
                {"id": s.get("id"), "name": s.get("name"), "status": s.get("status")}
                for s in stages
            ],
            "note": "no stage reported FAILED/UNSTABLE/ABORTED",
        }
    else:
        text, steps = _collect_stage_log(job_name, build_number, failed.get("id"))
        offset = max(0, len(text) - limit)
        result = {
            "failed_stage": {
                "id": failed.get("id"),
                "name": failed.get("name"),
                "status": failed.get("status"),
                "durationMillis": failed.get("durationMillis"),
            },
            "output": text[offset:],
            "offset": offset,
            "total_size": len(text),
            "truncated_from_start": offset > 0,
            "steps": steps,
        }
    return json.dumps(with_build_number(result, build_number, timestamp))


@tool()
def stop_build(job_name: str, build_number: int | str) -> str:
    """Stop a running build, escalating through /stop, /term and /kill.

    Reports which endpoint succeeded. If all fail with 401/403 the cause is
    usually server-side (missing Job/Cancel permission, or a Jenkins instance
    that requires a session-bound CSRF crumb for POST) rather than a bad token.
    """
    build_number, timestamp = resolve_build_number(job_name, build_number)
    client = get_jenkins_client()
    attempts = []
    for endpoint in ("stop", "term", "kill"):
        try:
            client.jenkins_request(
                req_lib.Request("POST", build_url(job_name, build_number, endpoint))
            )
            result = {"result": True, "endpoint": endpoint, "attempts": attempts}
            return json.dumps(with_build_number(result, build_number, timestamp))
        except Exception as exc:
            attempts.append({"endpoint": endpoint, "error": str(exc)[:300]})

    result = {
        "result": False,
        "attempts": attempts,
        "hint": (
            "All three stop endpoints failed. Verify the token can cancel builds: "
            "curl -X POST -u USER:TOKEN <build-url>/stop"
        ),
    }
    return json.dumps(with_build_number(result, build_number, timestamp))


@tool()
def delete_build(job_name: str, build_number: int) -> str:
    """Permanently delete a build from the build history."""
    client = get_jenkins_client()
    client.delete_build(job_name, build_number)
    return json.dumps({"result": True})


# A server for many users holds artifacts of all of them in memory, several times over while
# it answers, and clients over HTTP drop large answers anyway.
ARTIFACT_MAX_BYTES = 5 * 1024 * 1024
_artifact_slots = threading.BoundedSemaphore(4)


def _read_artifact(response) -> bytes:
    content = bytearray()
    declared = int(response.headers.get("Content-Length") or 0)
    for chunk in () if declared > ARTIFACT_MAX_BYTES else response.iter_content(64 * 1024):
        content += chunk
        if len(content) > ARTIFACT_MAX_BYTES:
            break
    if max(declared, len(content)) > ARTIFACT_MAX_BYTES:
        raise ValueError(f"the artifact is larger than {ARTIFACT_MAX_BYTES >> 20} MiB, the most this server returns")
    return bytes(content)


@tool()
def get_build_artifact(job_name: str, build_number: int | str, artifact_path: str) -> str:
    """Download a build artifact by its relative path. Returns text content directly, or base64-encoded content for binary files."""
    build_number, timestamp = resolve_build_number(job_name, build_number)
    client = get_jenkins_client()
    request = req_lib.Request("GET", build_url(job_name, build_number, f"artifact/{artifact_path}"))
    if serves_many_users():
        with _artifact_slots, closing(client.jenkins_request(request, stream=True)) as response:
            content = _read_artifact(response)
    else:
        content = client.jenkins_request(request).content
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        result = {
            "encoding": "base64",
            "content": base64.b64encode(content).decode("ascii"),
        }
        return json.dumps(with_build_number(result, build_number, timestamp))


@tool()
def get_running_builds(offset: int = 0, limit: int = 50) -> str:
    """List currently running builds across all nodes. Note: fetches all running builds first, then paginates client-side. On large instances with many executors this may be slow. Use offset/limit to paginate through results."""
    client = get_jenkins_client()
    all_builds = client.get_running_builds()
    page = all_builds[offset : offset + limit]
    return json.dumps({
        "items": page,
        "offset": offset,
        "limit": limit,
        "total": len(all_builds),
        "has_more": offset + limit < len(all_builds),
    })
