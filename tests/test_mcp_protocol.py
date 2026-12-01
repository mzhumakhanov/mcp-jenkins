# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Tests that go through the real MCP protocol (in-memory client <-> server).

Everything else calls tool functions directly, which cannot see how FastMCP
schedules them — and scheduling is where the head-of-line blocking lived.
"""

import json
import re
import threading
from importlib.metadata import version as package_version
from unittest.mock import MagicMock

import anyio
from mcp import ClientSession
from mcp.shared.memory import create_connected_server_and_client_session

import mcp_jenkins_client.tools  # noqa: F401  (registers every tool)
from mcp_jenkins_client.server import mcp, report_progress, tool


def test_blocking_tool_does_not_stall_other_calls(mock_client):
    """A tool blocked on Jenkins (a long wait, a stalled read) must not freeze the server.

    FastMCP runs sync tools directly on its event loop, so one blocking call
    used to stall every other request behind it.
    """
    release = threading.Event()
    version_returned = threading.Event()

    def slow_version():
        release.wait(3)  # safety cap: a blocked loop can never set `release`
        version_returned.set()
        return "2.401"

    mock_client.get_version.side_effect = slow_version
    mock_client.get_whoami.return_value = {"id": "someone"}

    async def scenario():
        async with create_connected_server_and_client_session(mcp) as client:
            async with anyio.create_task_group() as tg:
                tg.start_soon(client.call_tool, "get_version", {})
                await anyio.sleep(0.2)  # let get_version start and block
                try:
                    result = await client.call_tool("get_whoami", {})
                    # Snapshot before releasing: did whoami overtake the blocked call?
                    return result, version_returned.is_set()
                finally:
                    release.set()

    result, version_already_returned = anyio.run(scenario)
    assert '"someone"' in result.content[0].text
    assert not version_already_returned, "get_whoami waited behind the blocked get_version"


# --- progress notifications --------------------------------------------------
#
# A long call that sends nothing looks dead: the client aborted wait_for_build
# and search_build_console after long silences. Progress keeps them alive.


def _call_collecting_progress(name: str, args: dict):
    progress: list[tuple] = []

    async def on_progress(value, total, message):
        progress.append((value, total, message))

    async def scenario():
        async with create_connected_server_and_client_session(mcp) as client:
            return await client.call_tool(name, args, progress_callback=on_progress)

    result = anyio.run(scenario)
    assert not result.isError, result.content[0].text
    return result, progress


def _json_response(payload: dict):
    resp = MagicMock()
    resp.text = json.dumps(payload)
    return resp


def test_wait_for_build_reports_progress_while_waiting(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = [
        _json_response({"number": 42, "building": True, "result": None}),
        _json_response({"number": 42, "building": False, "result": "SUCCESS"}),
    ]
    result, progress = _call_collecting_progress(
        "wait_for_build",
        {"job_name": "my-job", "build_number": 42, "poll_interval_seconds": 2},
    )
    assert json.loads(result.content[0].text)["result"] == "SUCCESS"
    assert progress, "no progress sent while the build was still running"


def test_wait_for_queue_item_reports_why_it_is_waiting(mock_client):
    mock_client.get_queue_item.side_effect = [
        {"id": 100, "why": "Waiting for next available executor"},
        {"id": 100, "executable": {"number": 25, "url": "http://j/job/x/25/"}},
    ]
    _, progress = _call_collecting_progress(
        "wait_for_queue_item", {"queue_id": 100, "poll_interval_seconds": 1}
    )
    assert any("next available executor" in (msg or "") for _, _, msg in progress)


def test_search_build_console_reports_progress_on_large_logs(fake):
    fake.raw = b"just a line\n" * 300_000
    _, progress = _call_collecting_progress(
        "search_build_console",
        {"job_name": "my-job", "build_number": 1, "pattern": "never-matches"},
    )
    assert progress, "no progress sent while scanning a 300k-line log"


def test_progress_only_ever_increases():
    """MCP progress must increase; one call reports both download and scan positions."""
    @tool()
    def progress_probe() -> str:
        for value in (1, 1, 3, 2, 5):
            report_progress(value)
        return "ok"

    try:
        _, progress = _call_collecting_progress("progress_probe", {})
    finally:
        mcp.remove_tool("progress_probe")
    assert [value for value, _, _ in progress] == [1, 3, 5]


def test_search_through_the_mcp_protocol(fake):
    fake.raw = b"ERROR: one\nok\nERROR: two\n"
    result, _ = _call_collecting_progress(
        "search_build_console",
        {"job_name": "my-job", "build_number": 1, "pattern": "error",
         "from_offset": 1, "count_all": True},
    )
    found = json.loads(result.content[0].text)
    assert [m["line_number"] for m in found["matches"]] == [3]
    assert found["scanned_all"] is True


def test_build_number_accepts_a_number_and_an_alias(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = [
        _json_response({"number": 42, "result": "SUCCESS", "building": False}),
        _json_response({"number": 7, "timestamp": 123}),
        _json_response({"number": 7, "result": "FAILURE", "building": False}),
    ]
    numeric, _ = _call_collecting_progress(
        "get_build_status", {"job_name": "my-job", "build_number": 42}
    )
    aliased, _ = _call_collecting_progress(
        "get_build_status", {"job_name": "my-job", "build_number": "lastBuild"}
    )
    assert json.loads(numeric.content[0].text)["result"] == "SUCCESS"
    payload = json.loads(aliased.content[0].text)
    assert payload["result"] == "FAILURE"
    assert payload["build_number"] == 7


def test_delete_build_rejects_an_alias(mock_client):
    async def scenario():
        async with create_connected_server_and_client_session(mcp) as client:
            return await client.call_tool(
                "delete_build", {"job_name": "my-job", "build_number": "lastBuild"}
            )

    result = anyio.run(scenario)
    assert result.isError
    mock_client.delete_build.assert_not_called()


def _initialize_result(monkeypatch):
    """What the client receives from the server's initialize response."""
    received = {}
    original_initialize = ClientSession.initialize

    async def capturing_initialize(self):
        result = await original_initialize(self)
        received["result"] = result
        return result

    monkeypatch.setattr(ClientSession, "initialize", capturing_initialize)

    async def scenario():
        async with create_connected_server_and_client_session(mcp):
            pass

    anyio.run(scenario)
    return received["result"]


def test_server_reports_its_own_version(monkeypatch):
    """FastMCP has no version setting, so the SDK reported its own (mcp 1.x) instead."""
    server_info = _initialize_result(monkeypatch).serverInfo
    assert server_info.version == package_version("mcp-jenkins-client")


def test_server_sends_instructions_for_the_failed_build_loop(monkeypatch):
    """Clients that defer tool schemas see only tool names, never the docstrings.

    The instructions arrive up front, so they must name the tools of the
    trigger -> wait -> find-the-failure loop.
    """
    instructions = _initialize_result(monkeypatch).instructions or ""
    for name in (
        "build_job",
        "wait_for_queue_item",
        "wait_for_build",
        "get_failed_stage_log",
        "search_build_console",
    ):
        assert name in instructions


def test_instructions_name_only_registered_tools(monkeypatch):
    """A renamed or removed tool must not linger in the instructions."""
    instructions = _initialize_result(monkeypatch).instructions or ""
    named = set(re.findall(r"`([a-z_]+)`", instructions))
    registered = {t.name for t in mcp._tool_manager.list_tools()}
    assert named, "instructions name no tools in backticks"
    assert named <= registered, f"not registered: {named - registered}"
