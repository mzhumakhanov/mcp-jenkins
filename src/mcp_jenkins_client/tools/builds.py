# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import base64
import json
import re
import time
from collections import deque

import requests as req_lib

from mcp_jenkins_client.server import tool, get_jenkins_client, report_progress
from mcp_jenkins_client.pagination import (
    build_url,
    fetch_console_chunk,
    iter_console_lines,
    job_url,
    log_position_slack,
    log_positions_exact,
    to_log_position,
)

# A single tool result larger than this reliably blows the MCP client's token
# cap, which drops the whole payload. Clamp rather than emit something unusable.
CONSOLE_MAX_BYTES = 100_000
SEARCH_CHAR_BUDGET = 200_000
MAX_LINE_CHARS = 2_000
WAIT_MAX_SECONDS = 3600
# How often search_build_console tells the client it is still scanning.
PROGRESS_EVERY_LINES = 100_000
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
def get_build_status(job_name: str, build_number: int) -> str:
    """Get just the status of a build — result, building, duration, timestamp.

    Cheap alternative to get_build_info when all you need is whether the build
    finished and how it ended. Use this for polling.
    """
    return json.dumps(_fetch_status(job_name, build_number))


@tool()
def wait_for_build(
    job_name: str,
    build_number: int,
    timeout_seconds: int = 300,
    poll_interval_seconds: int = 10,
) -> str:
    """Block until a build finishes, then return its final status.

    Waits at most timeout_seconds (default 300, max 3600). If the build is still
    running when the timeout expires, returns the current status with
    timed_out=true — call again to keep waiting.
    """
    timeout_seconds = max(1, min(int(timeout_seconds), WAIT_MAX_SECONDS))
    poll_interval_seconds = max(2, min(int(poll_interval_seconds), 60))
    deadline = time.monotonic() + timeout_seconds

    polls = 0
    while True:
        status = _fetch_status(job_name, build_number)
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
def get_build_info(job_name: str, build_number: int) -> str:
    """Get full details for a specific build including result, duration, and parameters. For just the status, prefer get_build_status."""
    client = get_jenkins_client()
    return json.dumps(client.get_build_info(job_name, build_number))


def _utf8_boundary(data: bytes, end: int) -> int:
    """Move ``end`` back so it does not split a UTF-8 character (forward if that empties it)."""
    if end >= len(data):
        return len(data)
    start = end
    while start > 0 and end - start < 3 and (data[start] & 0xC0) == 0x80:
        start -= 1  # back over continuation bytes to the lead byte
    lead = data[start]
    length = 4 if lead >= 0xF0 else 3 if lead >= 0xE0 else 2 if lead >= 0xC0 else 1
    if start + length <= end:
        return end  # the character before end is complete
    return start if start > 0 else min(len(data), start + length)


@tool()
def get_build_console_output(job_name: str, build_number: int, offset: int = 0, limit: int = 10000) -> str:
    """Read a byte range of a build's console log.

    Build logs reach hundreds of megabytes. To find something specific, use
    search_build_console instead of scanning with offsets — and when a pipeline
    stage failed, get_failed_stage_log is narrower still.

    limit is capped at 100000 bytes; paginate with next_offset from the response.
    offset and next_offset are positions in Jenkins' raw log, so the text returned
    can be longer than next_offset - offset (Jenkins sends LF line ends as CRLF).
    A page never ends inside a CRLF pair or a multi-byte character.
    """
    offset = max(0, int(offset))
    requested = max(1, int(limit))
    limit = min(requested, CONSOLE_MAX_BYTES)

    data, total_size, _ = fetch_console_chunk(job_name, build_number, offset)
    if offset > total_size:
        # Jenkins restarts from byte 0 when start is past the end; don't hand back the log head.
        # (Known only after the response arrives, so the whole log was downloaded for this.)
        return json.dumps({
            "output": "",
            "offset": offset,
            "next_offset": total_size,
            "total_size": total_size,
            "has_more": False,
            "note": "offset is past the end of the log",
        })
    end = _utf8_boundary(data, min(limit, len(data)))
    if 0 < end < len(data) and data[end - 1] == ord("\r") and data[end] == ord("\n"):
        # Keep a CRLF pair on one page; the CR may be one Jenkins added.
        end = end - 1 if end > 1 else end + 1
    window = data[:end]
    # offset/next_offset are raw log positions; the text Jenkins sends is longer.
    # This needs len(data) of the WHOLE tail (fetch_console_chunk reads to the end):
    # a future "fetch only limit bytes" change must also change this conversion.
    next_offset = offset + to_log_position(
        len(window), window.count(b"\r\n"), len(data), total_size - offset)

    result = {
        "output": window.decode("utf-8", "replace"),
        "offset": offset,
        "next_offset": next_offset,
        "total_size": total_size,
        "has_more": next_offset < total_size,
    }
    if requested > CONSOLE_MAX_BYTES:
        result["note"] = (
            f"limit {requested} capped to {CONSOLE_MAX_BYTES} bytes; "
            "use search_build_console to locate relevant sections"
        )
    return json.dumps(result)


@tool()
def search_build_console(
    job_name: str,
    build_number: int,
    pattern: str,
    context_lines: int = 2,
    max_matches: int = 50,
    ignore_case: bool = True,
) -> str:
    """Search a build's console log with a regex and return matching lines with context.

    Streams the log server-side, so this works on multi-hundred-MB logs that are
    impractical to page through with get_build_console_output. Each match reports
    its line number and byte offset — feed that offset back to
    get_build_console_output to read around it. An offset is never after its
    line; it may sit up to offset_slack bytes before it (0 unless the log mixes
    Windows and Linux line endings, when it can reach thousands of bytes), so
    read with limit >= offset_slack + the length you need.

    Scans the whole log once even after max_matches is reached, so total_matches
    is an exact count; on a very large log expect one full read. Prefer
    get_failed_stage_log when you already know a pipeline stage failed.

    Args:
        pattern: Python regex (re.search) matched per line, e.g. 'error|FAILED|Traceback'
        context_lines: Lines of context on each side of a match (0-20, default 2)
        max_matches: Maximum matches to return (1-200, default 50)
        ignore_case: Case-insensitive matching (default True)
    """
    regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    context_lines = max(0, min(int(context_lines), 20))
    max_matches = max(1, min(int(max_matches), 200))

    # Context lines are clipped exactly like matched lines. A single 400 KB line
    # (base64 blob, `set -x` dump) would otherwise land in `before`/`after`
    # untruncated and blow the response the caller can actually accept.
    before: deque = deque(maxlen=context_lines)
    matches: list[dict] = []
    pending: list[dict] = []
    total_matches = 0
    used_chars = 0
    lines_scanned = 0
    stats: dict = {}

    for lineno, sent_offset, line, crlf_before in iter_console_lines(
        job_name, build_number, stats=stats
    ):
        lines_scanned = lineno
        if lineno % PROGRESS_EVERY_LINES == 0:
            report_progress(lineno, None, f"scanned {lineno} lines, {total_matches} matches")
        clipped = line[:MAX_LINE_CHARS]

        for entry in list(pending):
            entry["after"].append(clipped)
            used_chars += len(clipped)
            if len(entry["after"]) >= context_lines:
                pending.remove(entry)

        if regex.search(line):
            total_matches += 1
            if len(matches) < max_matches and used_chars < SEARCH_CHAR_BUDGET:
                entry = {
                    "line_number": lineno,
                    "byte_offset": (sent_offset, crlf_before),  # resolved after the scan
                    "line": clipped,
                    "before": list(before),
                    "after": [],
                }
                used_chars += len(clipped) + sum(len(x) for x in entry["before"])
                matches.append(entry)
                if context_lines:
                    pending.append(entry)

        before.append(clipped)

    # Raw log positions need the totals, known only once the whole log is read.
    totals = (stats["sent_total"], stats["raw_total"])
    for entry in matches:
        sent_offset, crlf_before = entry["byte_offset"]
        entry["byte_offset"] = to_log_position(sent_offset, crlf_before, *totals)
        entry["offset_slack"] = log_position_slack(crlf_before, *totals, stats["crlf_total"])

    return json.dumps({
        "matches": matches,
        "offsets_exact": log_positions_exact(
            stats["sent_total"], stats["raw_total"], stats["crlf_total"]),
        "returned": len(matches),
        "total_matches": total_matches,
        "truncated": total_matches > len(matches),
        "lines_scanned": lines_scanned,
        "pattern": pattern,
    })


@tool()
def get_build_env_vars(job_name: str, build_number: int) -> str:
    """Get environment variables used in a specific build."""
    client = get_jenkins_client()
    return json.dumps(client.get_build_env_vars(job_name, build_number))


@tool()
def get_build_test_report(job_name: str, build_number: int) -> str:
    """Get test results for a specific build including pass/fail/skip counts."""
    client = get_jenkins_client()
    return json.dumps(client.get_build_test_report(job_name, build_number))


def _strip_links(obj):
    if isinstance(obj, dict):
        return {k: _strip_links(v) for k, v in obj.items() if k != "_links"}
    if isinstance(obj, list):
        return [_strip_links(v) for v in obj]
    return obj


@tool()
def get_build_stages(job_name: str, build_number: int, include_links: bool = False) -> str:
    """Get pipeline stage information for a build (requires Pipeline job).

    Returns each stage's id, name, status and duration. Pass a stage id to
    get_stage_log to read only that stage's output. The wfapi _links blob is
    stripped by default because the stage id is all the log tools need.
    """
    client = get_jenkins_client()
    stages = client.get_build_stages(job_name, build_number)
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
    build_number: int,
    stage_id: str,
    offset: int = 0,
    limit: int = 10000,
) -> str:
    """Read the log of a single pipeline stage, identified by its wfapi stage id.

    Get stage ids from get_build_stages. This is far narrower than the whole
    build log — prefer it when you already know which stage failed. limit is
    capped at 100000 characters.
    """
    offset = max(0, int(offset))
    limit = min(max(1, int(limit)), CONSOLE_MAX_BYTES)

    text, steps = _collect_stage_log(job_name, build_number, stage_id)
    window = text[offset : offset + limit]
    return json.dumps({
        "stage_id": stage_id,
        "output": window,
        "offset": offset,
        "next_offset": offset + len(window),
        "total_size": len(text),
        "has_more": offset + len(window) < len(text),
        "steps": steps,
    })


@tool()
def get_failed_stage_log(job_name: str, build_number: int, limit: int = 10000) -> str:
    """Find the first failed pipeline stage of a build and return the tail of its log.

    One call replaces the usual get_build_stages → hunt-through-console-output
    loop. Returns the *end* of the stage log, where the failure almost always is.
    limit is capped at 100000 characters.
    """
    limit = min(max(1, int(limit)), CONSOLE_MAX_BYTES)
    client = get_jenkins_client()
    stages = (client.get_build_stages(job_name, build_number) or {}).get("stages") or []

    failed = next((s for s in stages if s.get("status") in FAILED_STATUSES), None)
    if failed is None:
        return json.dumps({
            "failed_stage": None,
            "stages": [
                {"id": s.get("id"), "name": s.get("name"), "status": s.get("status")}
                for s in stages
            ],
            "note": "no stage reported FAILED/UNSTABLE/ABORTED",
        })

    text, steps = _collect_stage_log(job_name, build_number, failed.get("id"))
    offset = max(0, len(text) - limit)
    return json.dumps({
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
    })


@tool()
def stop_build(job_name: str, build_number: int) -> str:
    """Stop a running build, escalating through /stop, /term and /kill.

    Reports which endpoint succeeded. If all fail with 401/403 the cause is
    usually server-side (missing Job/Cancel permission, or a Jenkins instance
    that requires a session-bound CSRF crumb for POST) rather than a bad token.
    """
    client = get_jenkins_client()
    attempts = []
    for endpoint in ("stop", "term", "kill"):
        try:
            client.jenkins_request(
                req_lib.Request("POST", build_url(job_name, build_number, endpoint))
            )
            return json.dumps({
                "result": True,
                "endpoint": endpoint,
                "attempts": attempts,
            })
        except Exception as exc:
            attempts.append({"endpoint": endpoint, "error": str(exc)[:300]})

    return json.dumps({
        "result": False,
        "attempts": attempts,
        "hint": (
            "All three stop endpoints failed. Verify the token can cancel builds: "
            "curl -X POST -u USER:TOKEN <build-url>/stop"
        ),
    })


@tool()
def delete_build(job_name: str, build_number: int) -> str:
    """Permanently delete a build from the build history."""
    client = get_jenkins_client()
    client.delete_build(job_name, build_number)
    return json.dumps({"result": True})


@tool()
def get_build_artifact(job_name: str, build_number: int, artifact_path: str) -> str:
    """Download a build artifact by its relative path. Returns text content directly, or base64-encoded content for binary files."""
    client = get_jenkins_client()
    url = build_url(job_name, build_number, f"artifact/{artifact_path}")
    response = client.jenkins_request(req_lib.Request("GET", url))
    try:
        response.content.decode("utf-8")
        return response.text
    except UnicodeDecodeError:
        return json.dumps({
            "encoding": "base64",
            "content": base64.b64encode(response.content).decode("ascii"),
        })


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
