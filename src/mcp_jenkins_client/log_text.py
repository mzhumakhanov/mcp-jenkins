# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Local copies of build logs: the text exactly as Jenkins sent it, downloaded on demand.

A copy is ``<key>.log``: a ``HEADER_BYTES`` JSON header, then the text from byte 0.
Text offsets exclude the header. Saves swap a whole temp file in with ``os.replace``,
so a reader never sees a half-written copy.
"""

import hashlib
import json
import os
import secrets
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import requests

from mcp_jenkins_client.config import Settings
from mcp_jenkins_client.pagination import build_url
from mcp_jenkins_client.server import get_jenkins_client

HEADER_BYTES = 256
READ_BYTES = 1024 * 1024  # local reads
DOWNLOAD_BYTES = 64 * 1024  # iter_content chunk size


def build_key(job_name: str, build_number: int, timestamp: int) -> str:
    """Name of a build's copy; the timestamp keeps a recreated job from reusing one."""
    server = get_jenkins_client().server
    return hashlib.sha256(f"{server}\n{job_name}\n{build_number}\n{timestamp}".encode()).hexdigest()


def cache_dir() -> Path | None:
    """The copies' directory (created), or ``None`` when the cache is off."""
    if Settings().jenkins_log_cache_mb == 0:
        return None
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    path = Path(base) / "mcp-jenkins-client" / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _header(raw: int, finished: bool) -> bytes:
    header = {"v": 1, "kind": "exact", "raw": raw, "margin": 0, "finished": finished}
    return json.dumps(header).encode().ljust(HEADER_BYTES - 1) + b"\n"


@contextmanager
def log_chunks(
    job_name: str, build_number: int, start: int = 0, timestamp: int | None = None
) -> Iterator["LogReader"]:
    """The log text from offset ``start``, as a ``LogReader``.

    Without ``timestamp`` the key request fetches it first; that raises for a deleted
    build, so its copy is never served."""
    if timestamp is None:
        url = build_url(job_name, build_number, "api/json")
        response = get_jenkins_client().jenkins_request(
            requests.Request("GET", url, params={"tree": "timestamp"})
        )
        timestamp = response.json()["timestamp"]
    directory = cache_dir()
    path = directory / f"{build_key(job_name, build_number, timestamp)}.log" if directory else None
    reader = LogReader(build_url(job_name, build_number, "logText/progressiveText"), path, start)
    try:
        yield reader
    finally:
        reader.close()


class LogReader:
    """Iterates ``bytes`` chunks of the log text from ``start``: the local copy first,
    then a download from where the copy ends, appended to the copy.

    ``length`` is the text length known so far; ``finished`` turns true once the log is
    known complete.
    """

    def __init__(self, url: str, path: Path | None, start: int):
        self._url, self._path, self._start = url, path, start
        self._copy, self._raw = None, 0  # open copy file; raw position its text ends at
        self.length, self.finished = 0, False
        if path is not None and path.exists():
            self._copy = open(path, "rb")
            header = json.loads(self._copy.read(HEADER_BYTES))
            os.utime(path)  # recently read: evicted last
            self._raw, self.finished = header["raw"], header["finished"]
            self.length = os.fstat(self._copy.fileno()).st_size - HEADER_BYTES
        self._chunks = self._iter()

    def __iter__(self) -> Iterator[bytes]:
        return self._chunks

    def close(self) -> None:
        self._chunks.close()
        if self._copy is not None:
            self._copy.close()

    def _iter(self) -> Iterator[bytes]:
        if self.finished:
            yield from self._local()
            return
        request = requests.Request("GET", self._url, params={"start": self._raw})
        response = get_jenkins_client().jenkins_request(request, stream=True)
        try:
            size = int(response.headers["X-Text-Size"])
            if size < self._raw:  # the log was replaced; Jenkins answered from byte 0
                self._copy.close()
                self._path.unlink(missing_ok=True)
                self._copy, self._raw, self.length = None, 0, 0
            yield from self._local()
            yield from self._download(response, size)
        finally:
            response.close()

    def _local(self) -> Iterator[bytes]:
        if self._copy is not None and self._start < self.length:
            self._copy.seek(HEADER_BYTES + self._start)
            yield from iter(lambda: self._copy.read(READ_BYTES), b"")

    def _download(self, response, size: int) -> Iterator[bytes]:
        tmp = self._open_temp() if self._path is not None else None
        try:
            if self._copy is not None:  # seed the temp file with the copy's text
                self._copy.seek(HEADER_BYTES)
                shutil.copyfileobj(self._copy, tmp)
            for chunk in response.iter_content(DOWNLOAD_BYTES):
                if tmp is not None:
                    tmp.write(chunk)
                offset = self.length
                self.length += len(chunk)
                if self.length > self._start:
                    yield chunk[max(0, self._start - offset):]
            headers = response.headers
            # A body ended by closing the connection may have been cut short silently.
            framed = headers.get("Transfer-Encoding") == "chunked" or "Content-Length" in headers
            more = headers.get("X-More-Data") == "true"
            self.finished = framed and not more
            if tmp is not None and framed:
                self._save(tmp, size, not more)
        finally:
            if tmp is not None:
                tmp.close()
                Path(tmp.name).unlink(missing_ok=True)

    def _open_temp(self):
        """A new temp file next to the copy, holding a placeholder header."""
        name = f"{self._path.stem}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
        tmp = open(self._path.with_name(name), "xb")
        tmp.write(_header(0, False))
        return tmp

    def _save(self, tmp, raw: int, finished: bool) -> None:
        tmp.seek(0)
        tmp.write(_header(raw, finished))
        tmp.close()
        on_disk = self._path.stat().st_size if self._path.exists() else 0
        if on_disk <= HEADER_BYTES + self.length:  # else another process got further
            os.replace(tmp.name, self._path)
