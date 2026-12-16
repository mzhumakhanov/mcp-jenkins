# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""One server for many users over HTTP (``MCP_TRANSPORT=http``).

Every tool call runs with the Jenkins credentials in the headers of the request that
carries it. Nothing here or in the tools may take them from anywhere else: not from the
session, not from an earlier call, not from the environment.
"""

import hashlib
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Generic, TypeVar

import anyio
import uvicorn
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse

from mcp_jenkins_client.config import ServerSettings

USERNAME_HEADER = "x-jenkins-username"
TOKEN_HEADER = "x-jenkins-token"
USER_VARIABLES = ("JENKINS_USERNAME", "JENKINS_API_TOKEN")

THREADS = 200  # calls at once; nearly all of them only wait for Jenkins
SWEEP_SECONDS = 30
STOP_SECONDS = 5  # for requests to end when told to stop; open streams, so running calls, are cut at once

Client = TypeVar("Client")


@dataclass(frozen=True)
class Caller:
    username: str
    token: str = field(repr=False)

    @property
    def key(self) -> str:
        """Stands for the credentials where they must not appear: sessions, the client store."""
        digest = hashlib.sha256()
        for part in (self.username.encode(), self.token.encode()):
            digest.update(len(part).to_bytes(8, "big") + part)
        return digest.hexdigest()


def caller_of(headers: Mapping[str, str]) -> Caller | None:
    """Who sent this request; None unless both headers carry something usable."""
    username = (headers.get(USERNAME_HEADER) or "").strip()
    token = (headers.get(TOKEN_HEADER) or "").strip()
    # A client that could not fill in its template sends the placeholder itself.
    if not username or not token or "{{" in username or "{{" in token:
        return None
    return Caller(username, token)


class ClientStore(Generic[Client]):
    """One Jenkins client per caller, so connections, cookies and crumbs never mix.

    Dropping a client only forgets it: a call that runs with it keeps its reference.
    """

    def __init__(self, build: Callable[[Caller], Client], idle_seconds: float = 900, limit: int = 500,
                 clock: Callable[[], float] = time.monotonic):
        self._build, self._idle, self._limit, self._clock = build, idle_seconds, limit, clock
        self._clients: OrderedDict[str, tuple[Client, float]] = OrderedDict()  # longest idle first
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._clients)

    def get(self, caller: Caller) -> Client:
        key = caller.key
        with self._lock:
            client, _ = self._clients.pop(key, None) or (self._build(caller), 0)
            self._clients[key] = (client, self._clock())
            while len(self._clients) > self._limit:
                self._clients.popitem(last=False)
        return client

    def sweep(self) -> None:
        oldest = self._clock() - self._idle
        with self._lock:
            while self._clients and next(iter(self._clients.values()))[1] < oldest:
                self._clients.popitem(last=False)

    def drop_all(self) -> None:
        with self._lock:
            self._clients.clear()


class OwnedSessions:
    """Tells the SDK who sends a request. The SDK then answers 404 to everybody but the
    caller who opened a session; without this, two callers on one session can get each
    other's answers."""

    def __init__(self, app):
        self._app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and (caller := caller_of(Headers(scope=scope))) is not None:
            user = AuthenticatedUser(AccessToken(token="", client_id=caller.key, scopes=[]))
            scope = {**scope, "user": user}
        await self._app(scope, receive, send)


def refuse_user_in_environment() -> None:
    """With credentials in the environment a mistake could run a call as that user."""
    for name in USER_VARIABLES:
        if os.environ.get(name):
            raise ValueError(f"{name} must not be set with MCP_TRANSPORT=http: "
                             "every request brings the credentials of its own user")


async def _health(_request):
    """Says that the server answers. Jenkins being down is not its illness."""
    return PlainTextResponse("ok")


def make_server(mcp: FastMCP, settings: ServerSettings) -> uvicorn.Server:
    """The server for ``run``; from here on every tool call needs its caller's credentials."""
    from mcp_jenkins_client import server

    refuse_user_in_environment()
    server.serve_many_users(settings)
    mcp._session_manager = None  # it can run only once
    mcp._custom_starlette_routes = []
    mcp.custom_route("/health", methods=["GET"])(_health)
    hosts = [host.strip() for host in settings.mcp_allowed_hosts.split(",") if host.strip()]
    mcp.settings.transport_security = TransportSecuritySettings(allowed_hosts=hosts)
    return uvicorn.Server(uvicorn.Config(
        OwnedSessions(mcp.streamable_http_app()), host=settings.mcp_host, port=settings.mcp_port,
        log_level="info", access_log=False, timeout_graceful_shutdown=STOP_SECONDS))


async def run(web: uvicorn.Server) -> None:
    from mcp_jenkins_client import server

    async def sweep():
        while True:
            await anyio.sleep(SWEEP_SECONDS)
            server._clients.sweep()

    anyio.to_thread.current_default_thread_limiter().total_tokens = THREADS
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(sweep)
        await web.serve()
        tasks.cancel_scope.cancel()
