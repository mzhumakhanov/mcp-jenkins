# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import contextvars
import functools
import math
import os
import sys
import threading
from importlib.metadata import PackageNotFoundError, version

import anyio
import anyio.from_thread
import jenkins
from mcp.server.fastmcp import FastMCP
from mcp.shared.session import RequestResponder
from mcp_jenkins_client.config import ServerSettings, Settings
from mcp_jenkins_client.http_mode import ClientStore, caller_of
from mcp_jenkins_client.patterns import Budget, budget
from requests.adapters import HTTPAdapter
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError, ReadTimeoutError
from urllib3.util.retry import Retry
from urllib3.util.util import reraise

# Sent to the client at initialize. A client that defers tool schemas shows
# only tool names until it loads one, so the docstrings that chain the main
# loop are unseen when the first tool is picked; this is. Backticks mark tool
# names only: tests check that each one is a registered tool.
INSTRUCTIONS = """\
Jenkins CI/CD. Most work is one loop: start a build, wait for it, find out why it failed.
- Start: `build_job` returns a queue_id; `wait_for_queue_item` turns it into a build_number.
- Wait: `wait_for_build` on that build_number. Call it again while timed_out is true. \
Right after a trigger, lastBuild is still the previous build.
- Why it failed: `get_failed_stage_log` for a Pipeline build; otherwise `search_build_console` \
with a regex such as 'error|FAILED|Traceback', then `get_build_console_output` at a match's byte_offset.
- Logs reach hundreds of MB: search them, do not page through them.
- Build numbers also accept lastBuild, lastSuccessfulBuild, lastFailedBuild and lastCompletedBuild.
"""

mcp = FastMCP("mcp-jenkins-client", instructions=INSTRUCTIONS)

# FastMCP takes no version, and without one the SDK reports its *own* version
# in serverInfo. Report ours, from the installed package (pyproject.toml).
try:
    mcp._mcp_server.version = version("mcp-jenkins-client")
except PackageNotFoundError:  # imported from a source tree that was never installed
    pass

# Set per tool call, inside its worker thread, to a function that relays
# progress to the MCP client. Unset when a tool is called directly.
_progress_sender: contextvars.ContextVar = contextvars.ContextVar("_progress_sender", default=None)
_cancelled: contextvars.ContextVar = contextvars.ContextVar("_cancelled", default=None)


class CallCancelled(BaseException):
    """Raised by report_progress in a tool's worker thread once the client cancelled the call.

    A BaseException, like asyncio.CancelledError, so ``except Exception`` cannot stop
    it unwinding the tool: a log reader that leaves ends a download no one else reads.
    """


def report_progress(progress: float, total: float | None = None, message: str | None = None) -> None:
    """Send an MCP progress notification for the tool call running in this thread.

    Long calls that stay silent look dead to the client, which aborts them.
    A value not larger than the last one sent for this call is skipped. A no-op
    when the tool was called directly (tests, scripts) or the client sent no
    progress token. Raises CallCancelled once the client has cancelled the call.
    """
    send = _progress_sender.get()
    if send is not None:
        send(progress, total, message)


def check_cancelled() -> None:
    """Raise CallCancelled once the client has cancelled the tool call running in this thread.

    For work that should end soon after a cancel but has no progress to report.
    """
    cancelled = _cancelled.get()
    if cancelled is not None and cancelled.is_set():
        raise CallCancelled


_cancel_with_response = RequestResponder.cancel


async def _cancel_without_response(self: RequestResponder) -> None:
    """Handle notifications/cancelled: stop the request and, over stdio, send nothing back.

    mcp 1.x answers a cancelled request with an error. The MCP spec says not to,
    and some clients drop the connection on a response to a request they cancelled.
    mcp 2.x sends none.

    A cancel that arrives before the request's handler has started is dropped, as
    mcp 1.x drops it: starting the handler replaces the cancel scope, so the call
    runs and answers. Marking it completed here would make that answer fail with
    "Request already responded to", which stops the server.

    Over HTTP the answer is what ends the HTTP request: without one it stays open.
    """
    if not self._entered:
        return
    if getattr(self.message_metadata, "request_context", None) is not None:
        return await _cancel_with_response(self)
    self._cancel_scope.cancel()
    self._completed = True


RequestResponder.cancel = _cancel_without_response


def tool():
    """Register a sync function as an MCP tool that runs in a worker thread.

    FastMCP calls sync tools directly on its event loop, so one blocking call
    (wait_for_build sleeping between polls, a slow log stream) stalled every
    other request until it returned. The function itself is returned unchanged,
    so tests and scripts keep calling it directly.

    A cancelled call returns at once and sends nothing more: progress goes out
    through a task inside the request's cancel scope. The worker thread cannot be
    killed; its next report_progress raises CallCancelled.
    """
    def decorator(fn):
        @functools.wraps(fn)  # FastMCP reads the signature through __wrapped__
        async def run_in_thread(**kwargs):
            ctx = mcp.get_context()
            cancelled = threading.Event()
            updates_in, updates_out = anyio.create_memory_object_stream(math.inf)
            last = None  # MCP progress must increase; one call may report from two places

            def send(progress, total, message):
                nonlocal last
                if cancelled.is_set():
                    raise CallCancelled
                if last is not None and progress <= last:
                    return
                last = progress
                try:
                    anyio.from_thread.run_sync(updates_in.send_nowait, (progress, total, message))
                except Exception:
                    pass  # best-effort: a lost progress update must not fail the call

            async def relay():
                async with updates_out:
                    async for update in updates_out:
                        try:
                            await ctx.report_progress(*update)
                        except Exception:
                            pass

            def call():  # in a copy of the context: nothing to reset
                _progress_sender.set(send)
                _cancelled.set(cancelled)
                budget.set(Budget())
                return fn(**kwargs)

            result = error = None
            async with anyio.create_task_group() as tg:
                tg.start_soon(relay)
                try:
                    result = await anyio.to_thread.run_sync(call, abandon_on_cancel=True)
                except anyio.get_cancelled_exc_class():
                    cancelled.set()
                    raise
                except Exception as exc:
                    error = exc  # raised here, it would reach the client as an ExceptionGroup
                finally:
                    updates_in.close()  # relay sends what is queued, then ends
            if error is not None:
                raise error
            return result

        mcp.add_tool(run_in_thread)
        return fn

    return decorator

class TimeoutAwareRetry(Retry):
    """Retry only failures where the request provably never reached Jenkins.

    A read timeout means Jenkins may already be processing the request, and a
    connect timeout is ambiguous; both are re-raised. NewConnectionError (a
    ConnectTimeoutError subclass) means the connection was never established,
    so retrying it is safe even for a POST.
    """

    def increment(self, method=None, url=None, response=None, error=None, _pool=None, _stacktrace=None):
        if isinstance(error, ReadTimeoutError) or (
            isinstance(error, ConnectTimeoutError) and not isinstance(error, NewConnectionError)
        ):
            raise reraise(type(error), error, _stacktrace)
        return super().increment(
            method=method, url=url, response=response, error=error, _pool=_pool, _stacktrace=_stacktrace
        )


class AnswerTooLarge(RuntimeError):  # a ValueError, python-jenkins would call bad JSON
    def __init__(self, what: str, limit: int):
        super().__init__(f"{what} is larger than {limit >> 20} MiB, the most this server loads")


def read_at_most(response, limit: int, what: str) -> bytes:
    """The body of a streamed response; a larger one is given up before it fills the memory."""
    content = bytearray()
    declared = int(response.headers.get("Content-Length") or 0)
    for chunk in () if declared > limit else response.iter_content(64 * 1024):
        content += chunk
        if len(content) > limit:
            break
    if max(declared, len(content)) > limit:
        response.close()
        raise AnswerTooLarge(what, limit)
    return bytes(content)


class LimitedAdapter(HTTPAdapter):
    """For a server of many users: whole answers of Jenkins are read with a limit. One
    test report of 40 MB took 575 MB of memory, and running out of it ends everybody's
    calls. Streamed answers (logs, artifacts) are left to their readers."""

    def __init__(self, limit: int, **kwargs):
        self._limit = limit
        super().__init__(**kwargs)

    def send(self, request, stream=False, **kwargs):
        response = super().send(request, stream=True, **kwargs)
        if not stream:
            response._content = read_at_most(response, self._limit, "the answer of Jenkins")
            response._content_consumed = True
        return response


def mount_adapter(client: jenkins.Jenkins, retries: int, max_answer: int | None = None) -> None:
    # python-jenkins mounts its own adapter on the bare "https" prefix, which
    # requests' default "https://" adapter outranks; mount on the full prefixes.
    kind = HTTPAdapter if max_answer is None else functools.partial(LimitedAdapter, max_answer)
    adapter = kind(
        pool_maxsize=40,
        max_retries=TimeoutAwareRetry(
            total=retries,
            backoff_factor=0.5,
            status_forcelist=(502, 503, 504),
            respect_retry_after_header=False,
            raise_on_status=False,
        ),
    )
    client._session.mount("https://", adapter)
    client._session.mount("http://", adapter)


def _connect(settings: ServerSettings, username: str, token: str, max_answer: int | None = None) -> jenkins.Jenkins:
    client = jenkins.Jenkins(
        settings.jenkins_url, username=username, password=token, timeout=settings.jenkins_timeout)
    mount_adapter(client, settings.jenkins_retries, max_answer)
    return client


_jenkins_client: jenkins.Jenkins | None = None  # the one user of a stdio server
_clients: ClientStore[jenkins.Jenkins] | None = None  # the users of an HTTP server; then the one above is not used


def serve_many_users(settings: ServerSettings) -> None:
    """From now on ``get_jenkins_client`` gives each call its own caller's client."""
    global _clients
    limit = settings.jenkins_max_answer_mb << 20
    _clients = ClientStore(lambda caller: _connect(settings, caller.username, caller.token, limit))


def serves_many_users() -> bool:
    return _clients is not None


def get_jenkins_client() -> jenkins.Jenkins:
    """The client of the user this tool call is for.

    Only for the thread that runs the tool. A thread a tool starts has no request: hand
    it the client.
    """
    global _jenkins_client
    if _clients is not None:
        try:
            request = mcp.get_context().request_context.request
        except ValueError:  # outside of a request
            request = None
        caller = caller_of(request.headers) if request is not None else None
        if caller is None:
            raise RuntimeError("No Jenkins credentials in this request: "
                               "add your Jenkins username and API token.")
        return _clients.get(caller)
    if _jenkins_client is None:
        settings = Settings()
        _jenkins_client = _connect(settings, settings.jenkins_username, settings.jenkins_api_token)
    return _jenkins_client


def reset_client() -> None:
    global _jenkins_client
    _jenkins_client = None


def main():
    import mcp_jenkins_client.tools  # noqa: F401

    transport = os.environ.get("MCP_TRANSPORT") or "stdio"
    if transport == "stdio":
        return mcp.run()
    try:
        if transport != "http":
            raise ValueError(f"MCP_TRANSPORT must be stdio or http, not {transport!r}")
        from mcp_jenkins_client import http_mode
        web = http_mode.make_server(mcp, ServerSettings())
    except ValueError as exc:  # a settings error, too
        print(f"mcp-jenkins-client: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    anyio.run(http_mode.run, web)
