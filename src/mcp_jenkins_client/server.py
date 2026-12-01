# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import contextvars
import functools
from importlib.metadata import PackageNotFoundError, version

import anyio
import anyio.from_thread
import jenkins
from mcp.server.fastmcp import FastMCP
from mcp_jenkins_client.config import Settings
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


def report_progress(progress: float, total: float | None = None, message: str | None = None) -> None:
    """Send an MCP progress notification for the tool call running in this thread.

    Long calls that stay silent look dead to the client, which aborts them.
    A value not larger than the last one sent for this call is skipped. A no-op
    when the tool was called directly (tests, scripts) or the client sent no
    progress token.
    """
    send = _progress_sender.get()
    if send is not None:
        send(progress, total, message)


def tool():
    """Register a sync function as an MCP tool that runs in a worker thread.

    FastMCP calls sync tools directly on its event loop, so one blocking call
    (wait_for_build sleeping between polls, a slow log stream) stalled every
    other request until it returned. The function itself is returned unchanged,
    so tests and scripts keep calling it directly.
    """
    def decorator(fn):
        @functools.wraps(fn)  # FastMCP reads the signature through __wrapped__
        async def run_in_thread(**kwargs):
            ctx = mcp.get_context()
            last = None  # MCP progress must increase; one call may report from two places

            def send(progress, total, message):
                nonlocal last
                if last is not None and progress <= last:
                    return
                last = progress
                try:
                    anyio.from_thread.run(ctx.report_progress, progress, total, message)
                except Exception:
                    pass  # best-effort: a lost progress update must not fail the call

            def call():
                token = _progress_sender.set(send)
                try:
                    return fn(**kwargs)
                finally:
                    _progress_sender.reset(token)

            return await anyio.to_thread.run_sync(call)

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


def mount_adapter(client: jenkins.Jenkins, retries: int) -> None:
    # python-jenkins mounts its own adapter on the bare "https" prefix, which
    # requests' default "https://" adapter outranks; mount on the full prefixes.
    adapter = HTTPAdapter(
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


_jenkins_client: jenkins.Jenkins | None = None


def get_jenkins_client() -> jenkins.Jenkins:
    global _jenkins_client
    if _jenkins_client is None:
        settings = Settings()
        client = jenkins.Jenkins(
            settings.jenkins_url,
            username=settings.jenkins_username,
            password=settings.jenkins_api_token,
            timeout=settings.jenkins_timeout,
        )
        mount_adapter(client, settings.jenkins_retries)
        _jenkins_client = client
    return _jenkins_client


def reset_client() -> None:
    global _jenkins_client
    _jenkins_client = None


def main():
    import mcp_jenkins_client.tools  # noqa: F401
    mcp.run()
