# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jenkins
import pytest
import requests
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError, ReadTimeoutError
from urllib3.util.retry import Retry

from mcp_jenkins_client.server import (
    TimeoutAwareRetry,
    get_jenkins_client,
    mount_adapter,
    reset_client,
)

_real_sleep = Retry.sleep


def test_timeout_aware_retry_increment():
    retry = TimeoutAwareRetry(total=3)
    with pytest.raises(ReadTimeoutError):
        retry.increment(method="GET", url="/", error=ReadTimeoutError(None, "/", "read timed out"))
    with pytest.raises(ConnectTimeoutError):
        retry.increment(method="GET", url="/", error=ConnectTimeoutError(None, "connect timed out"))
    new = retry.increment(method="GET", url="/", error=NewConnectionError(None, "connection refused"))
    assert isinstance(new, TimeoutAwareRetry)
    assert new.total == 2


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(Retry, "sleep", lambda self, response=None: None)

    class Handler(BaseHTTPRequestHandler):
        def _respond(self):
            self.server.calls.append((self.command, self.path))
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            status, headers, body = (
                self.server.script.pop(0) if self.server.script else (200, {}, b'{"jobs": []}')
            )
            try:
                if callable(status):
                    status(self)
                    return
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass  # a timed-out client has already hung up

        do_GET = _respond
        do_POST = _respond

        def log_message(self, *args):
            pass

    class Server(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            pass

    srv = Server(("127.0.0.1", 0), Handler)
    srv.script = []
    srv.calls = []
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _client(server, retries=3):
    client = jenkins.Jenkins(f"http://127.0.0.1:{server.server_address[1]}", timeout=0.2)
    mount_adapter(client, retries)
    return client


def test_get_503_then_200_succeeds(server):
    server.script = [(503, {}, b""), (200, {}, b'{"jobs": []}')]
    client = _client(server)
    response = client.jenkins_request(requests.Request("GET", client.server + "api/json"), add_crumb=False)
    assert response.json() == {"jobs": []}
    assert len(server.calls) == 2


def test_streamed_get_503_then_200_succeeds(server):
    server.script = [(503, {}, b""), (200, {}, b"log text")]
    client = _client(server)
    req = requests.Request("GET", client.server + "logText/progressiveText")
    assert client.jenkins_open_stream(req, add_crumb=False).content == b"log text"
    assert len(server.calls) == 2


def test_post_503_is_not_retried(server):
    server.script = [(503, {}, b""), (200, {}, b"")]
    client = _client(server)
    req = requests.Request("POST", client.server + "build")
    with pytest.raises(requests.exceptions.HTTPError) as excinfo:
        client.jenkins_request(req, add_crumb=False)
    assert excinfo.value.response.status_code == 503
    assert len(server.calls) == 1


def test_read_timeout_is_not_retried(server):
    def stall(handler):
        time.sleep(1)
        handler.send_response(200)
        handler.end_headers()

    server.script = [(stall, {}, b"")]
    client = _client(server)
    started = time.monotonic()
    # _request, not jenkins_request: the latter wraps Timeout in TimeoutException
    with pytest.raises(requests.exceptions.ReadTimeout):
        client._request(requests.Request("GET", client.server + "api/json"))
    assert time.monotonic() - started < 0.5
    assert len(server.calls) == 1


def test_retry_after_header_is_ignored(server, monkeypatch):
    monkeypatch.setattr(Retry, "sleep", _real_sleep)
    server.script = [(503, {"Retry-After": "300"}, b""), (200, {}, b'{"jobs": []}')]
    client = _client(server)
    started = time.monotonic()
    response = client.jenkins_request(requests.Request("GET", client.server + "api/json"), add_crumb=False)
    assert response.json() == {"jobs": []}
    assert time.monotonic() - started < 2
    assert len(server.calls) == 2


def test_exhausted_retries_raise_http_error(server):
    server.script = [(503, {}, b"")] * 4
    client = _client(server)
    with pytest.raises(requests.exceptions.HTTPError) as excinfo:
        client.jenkins_request(requests.Request("GET", client.server + "api/json"), add_crumb=False)
    assert excinfo.value.response.status_code == 503
    assert len(server.calls) == 4


def test_zero_retries_means_one_attempt(server):
    server.script = [(503, {}, b""), (200, {}, b'{"jobs": []}')]
    client = _client(server, retries=0)
    with pytest.raises(requests.exceptions.HTTPError):
        client.jenkins_request(requests.Request("GET", client.server + "api/json"), add_crumb=False)
    assert len(server.calls) == 1


def test_adapter_pool_maxsize(server):
    client = _client(server)
    adapter = client._session.get_adapter(client.server + "api/json")
    assert adapter._pool_maxsize == 40
    assert isinstance(adapter.max_retries, TimeoutAwareRetry)


def test_get_jenkins_client_mounts_adapter(monkeypatch):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.setenv("JENKINS_USERNAME", "admin")
    monkeypatch.setenv("JENKINS_API_TOKEN", "secret123")
    monkeypatch.setenv("JENKINS_RETRIES", "2")
    reset_client()
    try:
        client = get_jenkins_client()
        adapter = client._session.get_adapter("https://jenkins.example.com/api/json")
        assert adapter._pool_maxsize == 40
        assert adapter.max_retries.total == 2
    finally:
        reset_client()
