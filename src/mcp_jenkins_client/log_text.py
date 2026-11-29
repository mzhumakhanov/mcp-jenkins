# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Local copies of build logs: the text exactly as Jenkins sent it, downloaded on demand.

A copy is ``<key>.log``: a ``HEADER_BYTES`` JSON header, then the text from byte 0.
Text offsets exclude the header. Saves swap a whole temp file in with ``os.replace``,
so a reader never sees a half-written copy.

Within a process a build has at most one download at a time, a background thread
that every reader of that build follows.
"""

import hashlib
import json
import os
import secrets
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import requests

from mcp_jenkins_client.config import Settings
from mcp_jenkins_client.pagination import build_url
from mcp_jenkins_client.server import get_jenkins_client, report_progress

HEADER_BYTES = 256
READ_BYTES = 1024 * 1024  # local reads
DOWNLOAD_BYTES = 64 * 1024  # iter_content chunk size

# Guards _downloads. In this process a copy file changes only under it, so a reader
# that opens a copy under it sees the copy its download started from.
_lock = threading.Lock()
_downloads: dict[Path, "_Download"] = {}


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


def _write_chunk(fh, data: bytes) -> None:
    """Every write to a temp file; flushed, so readers' own handles see it."""
    fh.write(data)
    fh.flush()


def _open_copy(path: Path):
    """The copy's open file, header and text length; ``(None, None, 0)`` without one."""
    try:
        fh = open(path, "rb")
    except FileNotFoundError:
        return None, None, 0
    try:
        header = json.loads(fh.read(HEADER_BYTES))
    except BaseException:
        fh.close()
        raise
    return fh, header, os.fstat(fh.fileno()).st_size - HEADER_BYTES


def _framing(headers) -> tuple[bool, bool]:
    """Whether the body's end is known, and whether the log is complete."""
    # A body ended by closing the connection may have been cut short silently.
    framed = headers.get("Transfer-Encoding") == "chunked" or "Content-Length" in headers
    return framed, framed and headers.get("X-More-Data") != "true"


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


class _Download:
    """A build's one active download in this process: a thread appending to a temp file.

    The temp file holds new text at the same offsets as in the copy; the copy's own
    text is left out (readers read it from the copy) and written in only when saving.
    ``published`` is how much text readers may read. It covers the copy only once the
    response showed the copy is still current. Readers read every field under ``cond``.
    """

    def __init__(self, url: str, path: Path):
        self.cond = threading.Condition()
        self.readers = 0
        self.copy_len = self.published = 0
        self.done = self.finished = False
        self.error: Exception | None = None
        self._url, self._path = url, path
        self._copy, header, self._copy_size = _open_copy(path)
        self._raw = header["raw"] if header else 0
        name = f"{path.stem}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
        try:
            self.tmp = open(path.with_name(name), "xb")
        except BaseException:
            if self._copy is not None:
                self._copy.close()
            raise
        threading.Thread(target=self._run, daemon=True).start()

    def _publish(self, published: int, copy_len: int) -> None:
        with self.cond:
            self.published, self.copy_len = published, copy_len
            self.cond.notify_all()

    def _run(self) -> None:
        error, finished = None, False
        try:
            finished = self._fetch()
        except Exception as exc:  # reaches every reader still following
            error = exc
        finally:
            with self.cond:
                self.done, self.error, self.finished = True, error, finished
                self.cond.notify_all()

    def _fetch(self) -> bool:
        """Download to the end of the response and save; whether the log is complete."""
        saved = None  # text length of a temp file that became a whole copy
        try:
            request = requests.Request("GET", self._url, params={"start": self._raw})
            with closing(get_jenkins_client().jenkins_request(request, stream=True)) as response:
                size = int(response.headers["X-Text-Size"])
                copy_len = self._copy_size
                if size < self._raw:  # the log was replaced; Jenkins answered from byte 0
                    with _lock:
                        self._path.unlink(missing_ok=True)
                    self._copy.close()
                    self._copy, copy_len = None, 0
                self.tmp.seek(HEADER_BYTES + copy_len)
                end = copy_len
                self._publish(end, copy_len)
                for chunk in response.iter_content(DOWNLOAD_BYTES):
                    _write_chunk(self.tmp, chunk)
                    end += len(chunk)
                    self._publish(end, copy_len)
                framed, finished = _framing(response.headers)
            if framed and (end > copy_len or finished):  # an empty poll changes nothing
                self.tmp.seek(HEADER_BYTES)
                if self._copy is not None:
                    self._copy.seek(HEADER_BYTES)
                    for piece in iter(lambda: self._copy.read(READ_BYTES), b""):
                        _write_chunk(self.tmp, piece)
                self.tmp.seek(0)
                _write_chunk(self.tmp, _header(size, finished))
                saved = end
            return finished
        finally:
            with _lock:  # leave the registry as the copy changes: later readers see the result
                del _downloads[self._path]
                self.tmp.close()
                if self._copy is not None:
                    self._copy.close()
                if saved is not None:
                    try:
                        on_disk = self._path.stat().st_size
                    except FileNotFoundError:
                        on_disk = 0
                    if on_disk <= HEADER_BYTES + saved:  # else another process got further
                        os.replace(self.tmp.name, self._path)
                Path(self.tmp.name).unlink(missing_ok=True)


class LogReader:
    """Iterates ``bytes`` chunks of the log text from ``start``: a finished copy alone,
    otherwise the copy and the build's shared download, as the download extends it.

    ``length`` is the text length known so far; ``finished`` turns true once the log is
    known complete. Creating a reader registers it with the download; ``close``
    unregisters it.
    """

    def __init__(self, url: str, path: Path | None, start: int):
        self._start = start
        self._chunks = self._copy = self._text = self._download = None
        self.length, self.finished = 0, False
        try:
            self._chunks = self._stream(url) if path is None else self._open(url, path)
        except BaseException:
            self.close()
            raise

    def __iter__(self) -> Iterator[bytes]:
        return self._chunks

    def close(self) -> None:
        if self._chunks is not None:
            self._chunks.close()
        if self._download is not None:
            with self._download.cond:
                self._download.readers -= 1
        for fh in (self._copy, self._text):
            if fh is not None:
                fh.close()

    def _open(self, url: str, path: Path) -> Iterator[bytes]:
        with _lock:
            self._copy, header, size = _open_copy(path)
            if header is not None:
                os.utime(path)  # recently read: evicted last
                if header["finished"]:
                    self.length, self.finished = size, True
                    return self._read(self._start, size, size)
            download = _downloads.get(path)
            if download is None:
                download = _downloads[path] = _Download(url, path)
            self._text = open(download.tmp.name, "rb")
            with download.cond:
                download.readers += 1
            self._download = download
        return self._follow()

    def _follow(self) -> Iterator[bytes]:
        download, pos, mb = self._download, self._start, 0
        while True:
            with download.cond:
                published = download.published
                if published <= pos and not download.done and published // 1_000_000 <= mb:
                    download.cond.wait()
                end, copy_len = download.published, download.copy_len
                done, error, finished = download.done, download.error, download.finished
            self.length = end
            if pos < end:  # text published before an error is still exact
                yield from self._read(pos, end, copy_len)
                pos = end
            elif done:
                if error is not None:
                    raise error
                self.finished = finished
                return
            elif end // 1_000_000 > mb:  # waiting: the download thread has no MCP request
                mb = end // 1_000_000
                report_progress(end, None, f"downloaded {mb} MB")

    def _read(self, pos: int, end: int, copy_len: int) -> Iterator[bytes]:
        """Text ``[pos, end)``: below ``copy_len`` from the copy, the rest from the temp file."""
        while pos < end:
            fh, stop = (self._copy, copy_len) if pos < copy_len else (self._text, end)
            fh.seek(HEADER_BYTES + pos)
            piece = fh.read(min(READ_BYTES, stop - pos))
            if not piece:
                raise RuntimeError(f"log cache file ends early at {pos}; retry")
            pos += len(piece)
            yield piece

    def _stream(self, url: str) -> Iterator[bytes]:
        """Without the cache: straight from Jenkins, stopping when the reader stops."""
        request = requests.Request("GET", url, params={"start": 0})
        with closing(get_jenkins_client().jenkins_request(request, stream=True)) as response:
            for chunk in response.iter_content(DOWNLOAD_BYTES):
                offset = self.length
                self.length += len(chunk)
                if self.length > self._start:
                    yield chunk[max(0, self._start - offset):]
            self.finished = _framing(response.headers)[1]
