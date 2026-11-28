# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
import time

from mcp_jenkins_client.server import tool, get_jenkins_client, report_progress
from mcp_jenkins_client.pagination import paginated_request

WAIT_MAX_SECONDS = 3600


@tool()
def get_queue_info(offset: int = 0, limit: int = 50) -> str:
    """List queued items waiting to be built, with server-side pagination. Start with a small limit and paginate — busy instances may have many queued items."""
    return json.dumps(
        paginated_request(
            path="queue",
            list_field="items",
            tree_fields="id,task[name,url],why,blocked,buildable,stuck",
            offset=offset,
            limit=limit,
        )
    )


@tool()
def get_queue_item(queue_id: int) -> str:
    """Get full details for a specific queued item by its queue ID."""
    client = get_jenkins_client()
    return json.dumps(client.get_queue_item(queue_id))


@tool()
def wait_for_queue_item(
    queue_id: int,
    timeout_seconds: int = 300,
    poll_interval_seconds: int = 5,
) -> str:
    """Wait for a queued item to start building and return its build number.

    build_job returns a queue_id, but every other build tool needs a build
    number — this bridges the two. Blocks until Jenkins assigns an executor
    (at most timeout_seconds, default 300, max 3600).

    Returns started=true with build_number/build_url once running, cancelled=true
    if the item was cancelled, or timed_out=true with the current "why" reason.
    """
    timeout_seconds = max(1, min(int(timeout_seconds), WAIT_MAX_SECONDS))
    poll_interval_seconds = max(1, min(int(poll_interval_seconds), 60))
    deadline = time.monotonic() + timeout_seconds
    client = get_jenkins_client()

    polls = 0
    while True:
        item = client.get_queue_item(queue_id)
        polls += 1

        if item.get("cancelled"):
            return json.dumps({
                "queue_id": queue_id,
                "started": False,
                "cancelled": True,
                "polls": polls,
            })

        executable = item.get("executable") or {}
        if executable.get("number") is not None:
            return json.dumps({
                "queue_id": queue_id,
                "started": True,
                "cancelled": False,
                "timed_out": False,
                "build_number": executable.get("number"),
                "build_url": executable.get("url", ""),
                "polls": polls,
            })

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return json.dumps({
                "queue_id": queue_id,
                "started": False,
                "cancelled": False,
                "timed_out": True,
                "why": item.get("why"),
                "polls": polls,
                "note": "still queued; call wait_for_queue_item again to keep waiting",
            })
        elapsed = timeout_seconds - remaining
        report_progress(round(elapsed), timeout_seconds, item.get("why") or "still queued")
        time.sleep(min(poll_interval_seconds, remaining))


@tool()
def cancel_queue_item(queue_id: int) -> str:
    """Cancel a queued build by its queue ID."""
    client = get_jenkins_client()
    client.cancel_queue(queue_id)
    return json.dumps({"result": True})
