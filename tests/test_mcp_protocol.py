# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Tests that go through the real MCP protocol (in-memory client <-> server).

Everything else calls tool functions directly, which cannot see how FastMCP
schedules them — and scheduling is where the head-of-line blocking lived.
"""

import contextlib
import json
import re
import threading
import time
from importlib.metadata import version as package_version
from unittest.mock import MagicMock

import anyio
import pytest
from mcp import ClientSession
from mcp.shared.memory import (
    create_client_server_memory_streams,
    create_connected_server_and_client_session,
)
from mcp.shared.message import SessionMessage
from mcp.types import LATEST_PROTOCOL_VERSION, JSONRPCMessage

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


# --- cancellation --------------------------------------------------------------
#
# Some clients drop the whole stdio connection when a response or a progress
# notification arrives for a request they have cancelled. After a cancel, a call must
# go quiet and stop its work: a cancelled search kept downloading an 85 MB log.


@contextlib.asynccontextmanager
async def _raw_session():
    """Run the server on raw message streams and initialize it; yield send() and receive().

    ClientSession cannot send a cancel at an exact moment, and it hides messages it
    does not expect, so these tests speak JSON-RPC directly.
    """
    server = mcp._mcp_server
    async with create_client_server_memory_streams() as (client, server_streams):
        read, write = client

        async def send(message: dict):
            payload = JSONRPCMessage.model_validate({"jsonrpc": "2.0", **message})
            await write.send(SessionMessage(payload))

        async def receive() -> dict:
            message = (await read.receive()).message
            return message.model_dump(by_alias=True, exclude_none=True)

        async with anyio.create_task_group() as tg:
            tg.start_soon(server.run, *server_streams, server.create_initialization_options())
            try:
                await send({"id": 1, "method": "initialize", "params": {
                    "protocolVersion": LATEST_PROTOCOL_VERSION, "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"}}})
                await receive()
                await send({"method": "notifications/initialized"})
                yield send, receive
            finally:
                tg.cancel_scope.cancel()


def _cancel_probe_call():
    """Cancel a call that reports progress, right after its first update.

    Returns what the server sent after the cancel, split at the answer to a ping sent
    right behind it (a message already on its way may arrive before that answer), and
    whether the call's worker had stopped by the end.
    """
    stopped = threading.Event()

    @tool()
    def cancel_probe() -> str:
        try:
            for value in range(1, 500):  # safety cap: about 5 s
                report_progress(value)
                time.sleep(0.01)
            return "never cancelled"
        finally:
            stopped.set()

    async def scenario():
        async with _raw_session() as (send, receive):
            await send({"id": 2, "method": "tools/call", "params": {
                "name": "cancel_probe", "arguments": {}, "_meta": {"progressToken": "p"}}})
            assert (await receive())["method"] == "notifications/progress"
            await send({"method": "notifications/cancelled", "params": {"requestId": 2}})
            await send({"id": 3, "method": "ping"})
            before_ping = []
            while (message := await receive()).get("id") != 3:
                before_ping.append(message)
            after_ping = []
            with anyio.move_on_after(0.5):
                while True:
                    after_ping.append(await receive())
            worker_stopped = stopped.is_set()
        return before_ping, after_ping, worker_stopped

    try:
        return anyio.run(scenario)
    finally:
        mcp.remove_tool("cancel_probe")


def test_cancelled_call_gets_no_response():
    before_ping, after_ping, _ = _cancel_probe_call()
    assert [m for m in before_ping + after_ping if m.get("id") == 2] == []


def test_cancelled_call_sends_no_more_progress():
    _, after_ping, _ = _cancel_probe_call()
    assert after_ping == []


def test_cancelled_call_stops_its_work():
    *_, worker_stopped = _cancel_probe_call()
    assert worker_stopped


def test_cancel_before_the_call_starts_keeps_the_server_running():
    """A cancel that arrives before the call's handler has started must not stop the server.

    Starting the handler replaces the request's cancel scope, so such a cancel is lost and
    the call runs and answers, as mcp 1.x always did. Marking the request completed anyway
    made that answer fail with "Request already responded to", which stopped the server.
    """
    @tool()
    def quick_probe() -> str:
        return "done"

    async def scenario():
        async with _raw_session() as (send, receive):
            await send({"id": 2, "method": "tools/call", "params": {"name": "quick_probe", "arguments": {}}})
            await send({"method": "notifications/cancelled", "params": {"requestId": 2}})
            ids = []
            with anyio.move_on_after(0.5):  # let the call finish: its answer is where it broke
                while 2 not in ids:
                    ids.append((await receive()).get("id"))
            await send({"id": 3, "method": "ping"})
            with anyio.fail_after(5):
                while 3 not in ids:
                    ids.append((await receive()).get("id"))
            return ids

    try:
        assert 3 in anyio.run(scenario)
    finally:
        mcp.remove_tool("quick_probe")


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


def test_failing_tool_answers_with_its_own_error():
    """It said "unhandled errors in a TaskGroup (1 sub-exception)", whatever had failed."""
    @tool()
    def failing_probe() -> str:
        raise ValueError("no such job")

    async def call():
        async with create_connected_server_and_client_session(mcp._mcp_server) as session:
            return await session.call_tool("failing_probe", {})

    try:
        result = anyio.run(call)
    finally:
        mcp.remove_tool("failing_probe")
    assert result.isError is True
    assert "no such job" in result.content[0].text
    assert "TaskGroup" not in result.content[0].text


def test_every_call_gets_its_own_matching_budget():
    seen = []

    @tool()
    def budget_probe() -> str:
        from mcp_jenkins_client.patterns import budget
        seen.append(budget.get())
        return "ok"

    async def calls():
        async with create_connected_server_and_client_session(mcp._mcp_server) as session:
            await session.call_tool("budget_probe", {})
            await session.call_tool("budget_probe", {})

    try:
        anyio.run(calls)
    finally:
        mcp.remove_tool("budget_probe")
    assert None not in seen and seen[0] is not seen[1]


def test_cancelled_search_stops_soon(fake):
    """The progress report alone comes every 100,000 lines: too late on a log with long lines."""
    line = b"x" * 1000 + b"\n"
    fake.raw, fake.chunk_size = line * 20_000, 64 * 1024
    scanned = []

    class Slow:
        def __init__(self, *_):
            pass

        def search(self, text):
            scanned.append(text)
            time.sleep(0.001)
            return False

    async def scenario(monkeypatch):
        monkeypatch.setattr("mcp_jenkins_client.log_search.Pattern", Slow)
        async with _raw_session() as (send, _):
            await send({"id": 2, "method": "tools/call", "params": {
                "name": "search_build_console",
                "arguments": {"job_name": "my-job", "build_number": 1, "pattern": "y.z"}}})
            while len(scanned) < 100:
                await anyio.sleep(0.01)
            await send({"method": "notifications/cancelled", "params": {"requestId": 2}})
            await anyio.sleep(1)
            after = len(scanned)
            await anyio.sleep(0.5)
            return after, len(scanned)

    with pytest.MonkeyPatch.context() as monkeypatch:
        after, later = anyio.run(scenario, monkeypatch)
    assert after == later < 20_000
