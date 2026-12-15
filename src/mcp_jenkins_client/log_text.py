# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Local copies of build logs: the text exactly as Jenkins sent it, downloaded on demand.

A copy is ``<key>.log``: a ``HEADER_BYTES`` JSON header, then the text from byte 0,
ending at a line end unless the log is finished. Text offsets exclude the header. The
raw position of its end is ``exact`` or an ``estimate`` (a lower bound and how far
past it the end can be); an estimate resumes by finding the copy's tail in a download
started a little before the bound. Saves swap a whole temp file in with
``os.replace``, so a reader never sees a half-written copy.

Within a process a build has at most one download at a time, a background thread
that every reader of that build follows. It stops once the last reader has left.

The cache only makes reads faster: when it is off (``JENKINS_LOG_CACHE_MB=0`` or a
cache error) readers stream from Jenkins instead. After each save, copies unread for
``COPY_DAYS`` and stale temp files go, then the least recently read copies until the
rest fit the cap.
"""

import hashlib
import json
import os
import secrets
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager, suppress
from itertools import chain
from pathlib import Path

import requests

from mcp_jenkins_client.config import ServerSettings
from mcp_jenkins_client.pagination import build_url
from mcp_jenkins_client.server import get_jenkins_client, report_progress

HEADER_BYTES = 256
READ_BYTES = 1024 * 1024  # local reads
DOWNLOAD_BYTES = 64 * 1024  # iter_content chunk size
COPY_DAYS = 7  # copies unread this long are deleted
TMP_HOURS = 1  # temp files untouched this long are a dead process's leftovers
OVERLAP = 72 * 1024  # an estimate resumes this far before its lower bound
NEEDLES = (4 * 1024, 64 * 1024)  # tails of the copy looked for in the overlap, in turn
_CONTINUATION = bytes(range(0x80, 0xC0))  # UTF-8 bytes that start no character

# Guards _downloads. In this process a copy file changes only under it.
_lock = threading.Lock()
# Per Jenkins client, which is per user: a download runs with the credentials of the user
# it is for, and its error is that user's. Two users' downloads of one log relate like two
# processes': the copy either leaves is whole, and a shorter one never replaces a longer.
_downloads: dict[tuple[object, Path], "_Download"] = {}
# After a cache error: when to try again (``_now``), else False. A lone value needs no lock.
# A reader racing the switch may still start one cached download, which fails or works
# like any other.
_cache_off: float | bool = False
CACHE_OFF_SECONDS = 600
_now = time.monotonic


def lower_bound(start: int, nbytes: int, continuation_bytes: int, crlf: int) -> tuple[int, int]:
    """``(bound, margin)`` for a download from raw position ``start`` that received
    ``nbytes``: the raw position it reached is at least ``bound``, at most ``bound + margin``.

    Every character comes from at least one raw byte, except a CR Jenkins added before
    an LF, in any ASCII-compatible charset: the bound never passes the true position."""
    return start + (nbytes - continuation_bytes) - crlf, continuation_bytes + crlf


def build_key(job_name: str, build_number: int, timestamp: int) -> str:
    """Name of a build's copy; the timestamp keeps a recreated job from reusing one."""
    server = get_jenkins_client().server
    return hashlib.sha256(f"{server}\n{job_name}\n{build_number}\n{timestamp}".encode()).hexdigest()


def _turn_cache_off(error: Exception) -> None:
    """For a while; stdout is the MCP channel, so this goes to stderr."""
    global _cache_off
    _cache_off = _now() + CACHE_OFF_SECONDS
    print(f"mcp-jenkins-client: log cache off: {error}", file=sys.stderr)


@contextmanager
def _cache_write() -> Iterator[None]:
    """A cache write; failing (e.g. a full disk) turns the cache off, so a retry streams."""
    try:
        yield
    except OSError as exc:
        _turn_cache_off(exc)
        raise RuntimeError("log cache write failed; retry") from exc


def cache_dir() -> Path | None:
    """The copies' directory, created and private to this user, or ``None`` when the
    cache is off. A directory owned by someone else turns it off (POSIX only)."""
    if (_cache_off and _now() < _cache_off) or ServerSettings().jenkins_log_cache_mb == 0:
        return None
    try:
        base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
        path = Path(base) / "mcp-jenkins-client" / "logs"
        path.mkdir(parents=True, exist_ok=True)
        if hasattr(os, "getuid") and path.stat().st_uid != os.getuid():
            raise PermissionError(f"{path} is owned by another user")
        path.chmod(0o700)
        return path
    except Exception as exc:
        _turn_cache_off(exc)
        return None


def _remove(path: Path) -> bool:
    """Best effort: on Windows a file open elsewhere cannot be removed; eviction retries."""
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def evict(directory: Path, cap_bytes: int, now: float | None = None) -> None:
    """Deletes expired copies and stale temp files, then the oldest copies past the cap."""
    now = time.time() if now is None else now
    copies = []
    for pattern, max_age in (("*.log", COPY_DAYS * 86400), ("*.tmp-*", TMP_HOURS * 3600)):
        for path in directory.glob(pattern):
            with suppress(OSError):  # gone meanwhile
                st = path.stat()
                if now - st.st_mtime > max_age:
                    _remove(path)
                elif pattern == "*.log":
                    copies.append((st.st_mtime, st.st_size, path))
    total = sum(size for _, size, _ in copies)
    for _, size, path in sorted(copies):
        if total <= cap_bytes:
            break
        if _remove(path):
            total -= size


def _header(kind: str, raw: int, margin: int, finished: bool, text: int) -> bytes:
    """``raw`` is the raw position of the copy's end (``exact``) or its lower bound
    (``estimate``, at most ``margin`` early); ``text`` is the copy's length."""
    header = {"v": 1, "kind": kind, "raw": raw, "margin": margin, "finished": finished, "text": text}
    return json.dumps(header).encode().ljust(HEADER_BYTES - 1) + b"\n"


def _continuation(data: bytes) -> int:
    return len(data) - len(data.translate(None, _CONTINUATION))


def _take(chunks: Iterator[bytes], n: int) -> bytes:
    """At least ``n`` bytes from ``chunks``, fewer only if they end first."""
    head = bytearray()
    for chunk in chunks:
        head += chunk
        if len(head) >= n:
            break
    return bytes(head)


class _Received:
    """Counts over what one response sent, from its first byte, for ``lower_bound``."""

    def __init__(self, start: int):
        self.start = start  # raw position of the first byte
        self.nbytes = self.continuation = self.crlf = 0
        self.line_end = self.line_continuation = 0  # just after the last LF
        self.tail_ascii = True  # whether the bytes after it are ASCII
        self._last = b""

    def add(self, chunk: bytes) -> None:
        cut = chunk.rfind(b"\n") + 1
        head = _continuation(chunk[:cut])
        if cut:
            self.line_end, self.line_continuation = self.nbytes + cut, self.continuation + head
            self.tail_ascii = True
        self.tail_ascii = self.tail_ascii and chunk[cut:].isascii()
        self.continuation += head + _continuation(chunk[cut:])
        self.crlf += chunk.count(b"\r\n") + (self._last == b"\r" and chunk[:1] == b"\n")
        self.nbytes, self._last = self.nbytes + len(chunk), chunk[-1:]

    def bound(self) -> tuple[int, int]:
        """At the last line end; every CRLF comes before it."""
        return lower_bound(self.start, self.line_end, self.line_continuation, self.crlf)


def _write_chunk(fh, data: bytes) -> None:
    """Every write to a temp file; flushed, so readers' own handles see it."""
    fh.write(data)
    fh.flush()


def _open_copy(path: Path):
    """The copy's open file, header and text length; ``(None, None, 0)`` without one.

    An empty file is no copy: a replaced copy that could not be removed."""
    try:
        fh = open(path, "rb")
    except FileNotFoundError:
        return None, None, 0
    try:
        data = fh.read(HEADER_BYTES)
        header = json.loads(data) if data else None
    except BaseException:
        fh.close()
        raise
    if header is None:
        fh.close()
        return None, None, 0
    return fh, header, header.get("text", os.fstat(fh.fileno()).st_size - HEADER_BYTES)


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
    """A build's one active download for a user: a thread appending to a temp file.

    The temp file holds new text at the same offsets as in the copy; the copy's own
    text is left out (readers read it from the copy) and written in only when saving.
    ``published`` is how much text readers may read. It covers the copy only once the
    response showed the copy is still current. Readers read every field under ``cond``.

    The download stops once no reader is left (``stopped``); a reader arriving after
    that waits for ``done``, when the copy is saved, and resumes from it.
    """

    def __init__(self, client, url: str, path: Path):
        self.cond = threading.Condition()
        self.readers = 1  # the reader starting it, counted before the thread runs
        self.copy_len = self.published = 0
        self.done = self.finished = self.stopped = False
        self.error: BaseException | None = None
        # The thread has no MCP request, so it cannot ask who the user is.
        self._client, self._url, self._path = client, url, path
        self._copy, self._header, self._copy_size = _open_copy(path)
        self._broken: Exception | None = None  # the stream's error, raised once saved
        self._saved: int | None = None  # text length of the copy this download swapped in
        self.tmp = None
        name = f"{path.stem}.tmp-{os.getpid()}-{secrets.token_hex(4)}"
        try:
            with _cache_write():
                self.tmp = open(path.with_name(name), "xb")
            threading.Thread(target=self._run, daemon=True).start()
        except BaseException:
            self._close()
            if self.tmp is not None:
                _remove(Path(self.tmp.name))
            raise

    def _close(self) -> None:
        for fh in (self.tmp, self._copy):
            if fh is not None:
                fh.close()

    def _write(self, data: bytes) -> None:
        with _cache_write():
            _write_chunk(self.tmp, data)

    def _publish(self, published: int, copy_len: int) -> None:
        with self.cond:
            self.published, self.copy_len = published, copy_len
            self.cond.notify_all()

    def _run(self) -> None:
        error, finished = None, False
        try:
            finished = self._fetch()
        except BaseException as exc:  # reaches every reader still following
            error = exc
        finally:
            with self.cond:
                self.done, self.error, self.finished = True, error, finished
                self.cond.notify_all()
            self._trim()

    def _trim(self) -> None:
        """Drop the cut-off tail from the saved copy, once no reader follows the temp
        file anymore: followers read the published tail from it, so it cannot go while
        they are still reading. The open fd refers to the swapped-in copy; if another
        process replaced it meanwhile, to an unlinked file, and the cut harms no one."""
        try:
            if self._saved is not None:
                with self.cond:
                    self.cond.wait_for(lambda: self.readers == 0, timeout=5)
                    drained = self.readers == 0
                if drained:
                    with suppress(OSError):
                        os.ftruncate(self.tmp.fileno(), HEADER_BYTES + self._saved)
        finally:
            self.tmp.close()

    def _get(self, responses: ExitStack, start: int) -> Iterator[bytes]:
        """Closes the previous response and requests the log from raw ``start``: its
        chunks, counted in ``_got``. A start past the end is answered from byte 0."""
        responses.close()
        request = requests.Request("GET", self._url, params={"start": start})
        self._response = responses.enter_context(
            closing(self._client.jenkins_request(request, stream=True))
        )
        self._size = int(self._response.headers["X-Text-Size"])
        self._got = _Received(0 if self._size < start else start)
        return self._chunks(self._response, self._got)

    def _chunks(self, response, got: _Received) -> Iterator[bytes]:
        """The response's chunks, counted. Ends early once no reader is left (``stopped``)
        or the stream broke (``_broken``), so that what arrived can still be saved."""
        try:
            for chunk in response.iter_content(DOWNLOAD_BYTES):
                got.add(chunk)
                yield chunk
                with self.cond:
                    self.stopped = self.readers == 0
                if self.stopped:
                    return
        except Exception as exc:
            self._broken = exc

    def _discard(self) -> None:
        """The log was replaced: the copy goes, so that no later reader trusts it."""
        with _lock:
            if not _remove(self._path):  # Windows: open elsewhere
                with _cache_write():
                    open(self._path, "wb").close()  # emptied: never trusted
        self._copy.close()
        self._copy, self._header, self._copy_size = None, None, 0

    def _align(self, responses: ExitStack):
        """Requests the log and reads past what the copy holds: ``(chunks, lead)``, the
        new text and the response bytes before it; ``None`` if it stopped or broke first."""
        header, copy_len = self._header, self._copy_size
        if header is None or header["kind"] == "exact":
            start = header["raw"] if header else 0
            chunks = self._get(responses, start)
            if self._got.start < start:  # the log was replaced; answered from byte 0
                self._discard()
            self._publish(self._copy_size, self._copy_size)
            return chunks, 0
        self._copy.seek(HEADER_BYTES + max(0, copy_len - NEEDLES[-1]))
        tail = self._copy.read(min(copy_len, NEEDLES[-1]))
        start = max(0, header["raw"] - OVERLAP)
        chunks = self._get(responses, start)
        if self._got.start == start:
            self._publish(copy_len, copy_len)
            # Holds the copy's end: at most margin + OVERLAP raw bytes from this
            # request's start, each at most 3 bytes as sent (U+FFFD).
            window = 3 * (header["margin"] + OVERLAP)
            head = _take(chunks, window)
            if self.stopped or self._broken is not None:  # a part of the window proves nothing
                return None
            for needle in (tail[-n:] for n in NEEDLES):
                at = head.find(needle, 0, window)
                if at >= 0 and head.find(needle, at + 1, window) < 0:
                    return chain([head[at + len(needle):]], chunks), at + len(needle)
            # No unique match: from byte 0, which this response already is if it started there.
            chunks = self._get(responses, 0) if start else chain([head], chunks)
        first = self._skip(chunks, tail[-NEEDLES[0]:])
        if first is None:
            return None
        self._publish(copy_len, copy_len)
        return chain([first], chunks), copy_len

    def _skip(self, chunks: Iterator[bytes], needle: bytes) -> bytes | None:
        """Reads a response from byte 0 past the copy's length, which must end there with
        ``needle``: the bytes after it, or ``None`` if it stopped or broke first. It never
        writes, so readers following the copy keep valid text."""
        n, pos, held = self._copy_size, 0, b""
        for chunk in chunks:
            pos += len(chunk)
            held = (held + chunk)[-(len(needle) + len(chunk)):]
            if pos >= n:
                rest = len(held) - (pos - n)
                if held[rest - len(needle):rest] == needle:
                    return held[rest:]
                break
        if self.stopped or self._broken is not None:
            return None
        self._discard()  # shorter than the copy, or other text where its end was
        raise RuntimeError("the build's log was replaced on the server; retry")

    def _fetch(self) -> bool:
        """Download until the response ends or no reader is left, then save what arrived;
        whether the log is complete."""
        saved = None  # text length of a temp file that became a whole copy
        try:
            cap = ServerSettings().jenkins_log_cache_mb * 1024 * 1024
            with ExitStack() as responses:
                aligned = self._align(responses)
                if aligned is None:  # nothing appended: the old copy stays as it was
                    if self._broken is not None:
                        raise self._broken
                    return False
                chunks, lead = aligned
                old, copy_len = self._header, self._copy_size
                self.tmp.seek(HEADER_BYTES + copy_len)
                end = copy_len
                for chunk in chunks:
                    self._write(chunk)
                    end += len(chunk)
                    self._publish(end, copy_len)
                framed, finished = _framing(self._response.headers)
            got = self._got
            ended = framed and not self.stopped and self._broken is None
            finished = finished and ended
            cut = copy_len + got.line_end - lead  # the text's last line end
            if ended and (finished or got.tail_ascii):  # an ASCII tail's raw length is its own
                keep = end if finished else cut
                header = _header("exact", self._size - (end - keep), 0, finished, keep)
                changed = keep > copy_len or finished or (old is not None and old["kind"] == "estimate")
            else:
                keep, header, changed = cut, _header("estimate", *got.bound(), False, cut), cut > copy_len
            # An empty poll changes nothing; a copy over the cap on its own is not kept.
            if changed and HEADER_BYTES + keep <= cap:
                self.tmp.seek(HEADER_BYTES)
                if self._copy is not None:
                    self._copy.seek(HEADER_BYTES)
                    left = copy_len
                    while left:
                        piece = self._copy.read(min(READ_BYTES, left))
                        if not piece:
                            raise RuntimeError("log cache copy ends early; retry")
                        self._write(piece)
                        left -= len(piece)
                self.tmp.seek(0)
                self._write(header)
                saved = keep
            if self._broken is not None:
                raise self._broken
            return finished
        finally:
            with _lock:  # leave the registry as the copy changes: later readers see the result
                del _downloads[self._client, self._path]
                if self._copy is not None:
                    self._copy.close()
                    self._copy = None
                if saved is not None:
                    try:
                        on_disk = self._path.stat().st_size
                    except FileNotFoundError:
                        on_disk = 0
                    if on_disk <= HEADER_BYTES + saved:  # else another process got further
                        with suppress(OSError):  # Windows: the copy is open in another process
                            os.replace(self.tmp.name, self._path)
                        self._saved = saved
                    evict(self._path.parent, cap)
                _remove(Path(self.tmp.name))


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
                self._download.cond.notify_all()
        for fh in (self._copy, self._text):
            if fh is not None:
                fh.close()

    def _open(self, url: str, path: Path) -> Iterator[bytes]:
        client = get_jenkins_client()
        while True:
            with _lock:
                self._copy, header, size = _open_copy(path)
                if header is not None:
                    os.utime(path)  # recently read: evicted last
                    if header["finished"]:
                        self.length, self.finished = size, True
                        return self._read(self._start, size, size)
                download = _downloads.get((client, path))
                if download is None:
                    download = _Download(client, url, path)  # counts this reader
                    self._download = _downloads[client, path] = download
                else:
                    with download.cond:  # joining before the download stops cancels the stop
                        if not download.stopped:
                            download.readers += 1
                            self._download = download
                if self._download is not None:
                    self._text = open(self._download.tmp.name, "rb")
                    return self._follow()
                if self._copy is not None:
                    self._copy.close()
            with download.cond:  # stopping: resume from what it saves
                download.cond.wait_for(lambda: download.done)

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
            if fh is None:  # another process removed the copy after the download opened it
                raise RuntimeError("log cache copy was removed; retry")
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
