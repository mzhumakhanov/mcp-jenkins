# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""In-memory stand-in for Jenkins' build endpoints, wired into a mock client."""

import json
import threading
from urllib.parse import urlsplit

import jenkins
import requests

from mcp_jenkins_client.build_ref import ALIASES


class FakeResponse:
    def __init__(self, fake, headers, body):
        self._fake, self.headers, self._body = fake, headers, body

    @property
    def text(self):
        return self._body.decode("utf-8")

    def json(self):
        return json.loads(self.text)

    def iter_content(self, chunk_size=None):
        fake, sent = self._fake, 0
        for i in range(0, len(self._body), fake.chunk_size):
            if fake.fail_after is not None and sent >= fake.fail_after:
                raise requests.exceptions.ChunkedEncodingError("connection broken")
            if fake.throttle is not None:
                fake.throttle.wait()
            chunk = self._body[i:i + fake.chunk_size]
            sent += len(chunk)
            fake.bytes_sent += len(chunk)
            yield chunk

    def close(self):
        self._fake.closed += 1


class FakeJenkins:
    def __init__(self, number: int = 1):
        self.number = number
        self.raw = b""
        self.running = False
        self.charset = "utf-8"
        self.timestamp = 1_700_000_000_000
        self.chunk_size = 4096
        self.framing = "chunked"  # "chunked", "length" or "close"
        self.fail_after = None
        self.throttle: threading.Event | None = None
        self.deleted = False
        self.starts: list[int] = []
        self.bytes_sent = 0
        self.closed = 0

    def sends(self, raw: bytes) -> bytes:
        text = raw.decode(self.charset, "replace").replace("\r\n", "\n")
        return text.replace("\n", "\r\n").encode("utf-8")

    def install(self, mock_client) -> None:
        mock_client._get_job_folder.side_effect = self._folder_split
        mock_client.jenkins_request.side_effect = self._request

    @staticmethod
    def _folder_split(name):
        parts = name.split("/")
        folder = ("job/" + "/job/".join(parts[:-1]) + "/") if len(parts) > 1 else ""
        return folder, parts[-1]

    def _request(self, req, stream=False, **_):
        path = urlsplit(req.url).path
        if path.endswith("/logText/progressiveText"):
            return self._log(req.params["start"])
        if path.endswith("/api/json"):
            if self.deleted:
                raise jenkins.NotFoundException("deleted")
            if any(path.endswith(f"/{alias}/api/json") for alias in ALIASES):
                payload = {"number": self.number, "timestamp": self.timestamp}
            else:
                payload = {"timestamp": self.timestamp}
            return FakeResponse(self, {}, json.dumps(payload).encode())
        raise AssertionError(f"unexpected request {req.url}")

    def _log(self, start):
        self.starts.append(start)
        if start > len(self.raw):
            start = 0
        body = self.sends(self.raw[start:])
        headers = {"X-Text-Size": str(len(self.raw))}
        if self.running:
            headers["X-More-Data"] = "true"
        if self.framing == "chunked":
            headers["Transfer-Encoding"] = "chunked"
        elif self.framing == "length":
            headers["Content-Length"] = str(len(body))
        return FakeResponse(self, headers, body)
