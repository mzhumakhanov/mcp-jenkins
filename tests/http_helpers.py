# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""A fake Jenkins and a bare MCP client, both over real HTTP."""

import base64
import itertools
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

TIMESTAMP = 1_700_000_000_000


def token_of(user: str) -> str:
    return f"sekret-{user}"


class JenkinsServer:
    """Answers a user only with that user's token, and records who asked for what."""

    def __init__(self):
        self.seen: list[tuple[str, str, str]] = []  # (method, path, user)
        self.logs: dict[int, bytes] = {}  # build number -> finished log
        self.hidden: set[str] = set()  # users who may not see my-job
        self.gate = None  # an Event: logs send their second half after it
        self.fail_for: set[str] = set()  # users whose log download breaks off
        self.files: dict[str, tuple[bytes, bool]] = {}  # artifact -> (content, send its length?)
        self.sent = 0  # artifact bytes
        self.sending = self.most_sending = 0  # artifacts at the same time
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_GET(self):
                fake._answer(self, "GET")

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake._answer(self, "POST")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def users(self, part: str = "") -> set[str]:
        return {user for _, path, user in self.seen if part in path}

    def _answer(self, http, method):
        user, _, token = base64.b64decode((http.headers.get("Authorization") or "").removeprefix("Basic ")).decode().partition(":")
        path = http.path.split("?")[0]
        self.seen.append((method, http.path, user or "<nobody>"))
        if not user or token != token_of(user):
            return self._send(http, 401, b"who are you")
        if path == "/me/api/json":
            return self._json(http, {"fullName": user})
        if "/job/my-job/" in path and user in self.hidden:
            return self._send(http, 404, b"not found")
        if method == "POST" and path.startswith("/job/my-job/build"):
            return self._send(http, 201, b"", {"Location": f"{self.url}/queue/item/5/"})
        number = path.removeprefix("/job/my-job/").split("/")[0]
        if path.endswith("/logText/progressiveText"):
            return self._log(http, int(number), user)
        if "/artifact/" in path:
            return self._file(http, path.split("/artifact/")[1])
        if path.endswith("/testReport/api/json"):
            return self._file(http, "report")
        if path == f"/job/my-job/{number}/api/json":
            running = int(number) not in self.logs
            return self._json(http, {"number": int(number), "timestamp": TIMESTAMP, "building": running,
                                     "result": None if running else "SUCCESS", "duration": 0,
                                     "displayName": f"#{number}", "url": f"{self.url}{path}"})
        return self._send(http, 404, b"no such page")

    def _json(self, http, payload):
        self._send(http, 200, json.dumps(payload).encode(), {"Content-Type": "application/json"})

    def _send(self, http, status, body, headers=()):
        http.send_response(status)
        for name, value in dict(headers).items():
            http.send_header(name, value)
        http.send_header("Content-Length", str(len(body)))
        http.end_headers()
        http.wfile.write(body)

    def _log(self, http, number, user):
        start = int(dict(p.split("=") for p in http.path.split("?")[1].split("&")).get("start", 0))
        body = self.logs[number][start:]
        http.send_response(200)
        http.send_header("X-Text-Size", str(len(self.logs[number])))
        http.send_header("Content-Length", str(len(body)))
        http.end_headers()
        half = len(body) // 2
        http.wfile.write(body[:half])
        http.wfile.flush()
        if self.gate is not None:
            self.gate.wait(10)
        if user in self.fail_for:
            http.close_connection = True
            return http.connection.close()
        http.wfile.write(body[half:])

    def _file(self, http, name):
        with self.lock:
            self.sending += 1
            self.most_sending = max(self.most_sending, self.sending)
        try:
            self._send_file(http, *self.files[name])
        finally:
            with self.lock:
                self.sending -= 1

    def _send_file(self, http, content, sends_length):
        time.sleep(0.05)
        http.send_response(200)
        if sends_length:
            http.send_header("Content-Length", str(len(content)))
        else:
            http.close_connection = True
        http.end_headers()
        for i in range(0, len(content), 1 << 16):
            try:
                http.wfile.write(content[i:i + (1 << 16)])
            except OSError:  # the client left
                return
            self.sent += 1 << 16


_ids = itertools.count(1)


class Mcp:
    """One client of the server under test. ``call`` returns (HTTP status, answer message)."""

    def __init__(self, url: str, user: str | None = None, headers: dict | None = None):
        self.url, self.session = url, None
        if headers is None:
            headers = {"X-Jenkins-Username": user, "X-Jenkins-Token": token_of(user)} if user else {}
        self.headers = headers
        self.http = httpx.Client(timeout=30)

    def post(self, message: dict, session: str | None = None, headers: dict | None = None):
        sent = {"Accept": "application/json, text/event-stream", **(self.headers if headers is None else headers)}
        if session or self.session:
            sent["Mcp-Session-Id"] = session or self.session
        return self.http.post(self.url, json={"jsonrpc": "2.0", **message}, headers=sent)

    def open(self) -> "Mcp":
        answer = self.post({"id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "0"}}})
        answer.raise_for_status()
        self.session = answer.headers["mcp-session-id"]
        self.post({"method": "notifications/initialized"})
        return self

    def request(self, method: str, params: dict | None = None, id: int | None = None, **kwargs):
        id = next(_ids) if id is None else id
        answer = self.post({"id": id, "method": method, "params": params or {}}, **kwargs)
        if answer.status_code != 200:
            return answer.status_code, None
        for line in answer.text.splitlines():
            if line.startswith("data:") and (message := json.loads(line[5:] or "{}")).get("id") == id:
                return 200, message
        return 200, None

    def call(self, tool: str, arguments: dict | None = None, **kwargs):
        return self.request("tools/call", {"name": tool, "arguments": arguments or {}}, **kwargs)

    def text(self, tool: str, arguments: dict | None = None) -> str:
        status, message = self.call(tool, arguments)
        assert status == 200, status
        return message["result"]["content"][0]["text"]


def wait_until(condition, seconds: float = 5) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return condition()
