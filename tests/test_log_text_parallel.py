# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest
import requests

from mcp_jenkins_client import log_text
from mcp_jenkins_client.log_text import HEADER_BYTES, build_key, cache_dir, log_chunks

LINES = b"".join(b"line %03d\n" % i for i in range(100))  # sent as 100 lines of 10 bytes


def gate(fake):
    """Hold the download before every chunk; ``step(n)`` lets ``n`` more through.

    The barrier's timeout breaks a download a failed test left waiting."""
    barrier = threading.Barrier(2, timeout=5)
    fake.throttle = barrier

    def step(chunks=1):
        for _ in range(chunks):
            barrier.wait()

    return step


def take(reader, n):
    """Read ``reader`` until it has ``n`` bytes, then leave."""
    text = b""
    for chunk in reader:
        text += chunk
        if len(text) >= n:
            break
    return text


def read(start=0):
    with log_chunks("my-job", 1, start) as reader:
        return b"".join(reader)


def copy_path(fake):
    return cache_dir() / f"{build_key('my-job', 1, fake.timestamp)}.log"


def test_readers_answer_as_their_text_arrives(fake):
    fake.raw, fake.chunk_size = LINES, 100  # ten chunks, 10% each
    full = fake.sends(LINES)
    step = gate(fake)
    with ExitStack() as stack, ThreadPoolExecutor(3) as pool:
        readers = [stack.enter_context(log_chunks("my-job", 1)) for _ in range(3)]
        early, middle, late = (pool.submit(take, r, n) for r, n in zip(readers, (100, 500, 900)))
        step(1)
        assert early.result(timeout=5)[:100] == full[:100]
        assert not middle.done() and not late.done()
        step(4)
        assert middle.result(timeout=5)[:500] == full[:500]
        assert not late.done()
        step(4)
        assert late.result(timeout=5)[:900] == full[:900]
        step(1)
    assert read() == full
    assert fake.starts == [0]


def test_late_reader_joins_the_running_download(fake):
    fake.raw, fake.chunk_size = LINES, 100
    full = fake.sends(LINES)
    step = gate(fake)
    with ThreadPoolExecutor(1) as pool, log_chunks("my-job", 1) as first:
        whole = pool.submit(b"".join, first)
        step(5)
        with log_chunks("my-job", 1) as late:
            chunks = iter(late)
            head = next(chunks)  # served from what has arrived so far
            assert 0 < len(head) < len(full)
            step(5)
            assert head + b"".join(chunks) == full
        assert whole.result(timeout=5) == full
    assert fake.starts == [0]
    assert fake.closed == 1


def test_error_reaches_every_registered_reader(fake):
    fake.raw, fake.chunk_size, fake.fail_after = LINES, 10, 50
    step = gate(fake)
    with ExitStack() as stack, ThreadPoolExecutor(2) as pool:
        readers = [stack.enter_context(log_chunks("my-job", 1)) for _ in range(2)]
        both = [pool.submit(b"".join, r) for r in readers]
        step(5)  # the sixth chunk breaks the stream
        for future in both:
            with pytest.raises(requests.exceptions.ChunkedEncodingError):
                future.result(timeout=5)
        assert fake.closed == 1
        assert list(cache_dir().iterdir()) == []  # the temp file is gone
        fake.fail_after = fake.throttle = None
        assert read() == fake.sends(LINES)  # the failed readers are still registered
    assert len(fake.starts) == 2


def test_reader_leaving_through_an_exception_unregisters(fake):
    fake.raw, fake.throttle = LINES, threading.Event()
    with pytest.raises(ValueError):
        with log_chunks("my-job", 1):
            [download] = log_text._downloads.values()
            assert download.readers == 1
            raise ValueError
    assert download.readers == 0
    fake.throttle.set()
    with download.cond:  # the download still runs to the end
        assert download.cond.wait_for(lambda: download.done, timeout=5)
    path = copy_path(fake)
    assert path.read_bytes()[HEADER_BYTES:] == fake.sends(LINES)
    assert json.loads(path.read_bytes()[:HEADER_BYTES])["finished"] is True
    assert list(cache_dir().glob("*.tmp-*")) == []
    assert fake.closed == 1
    assert log_text._downloads == {}


def test_waiting_reader_reports_progress_per_megabyte(fake, monkeypatch):
    fake.raw = (b"x" * 99 + b"\n") * 35_000  # 3.535 MB as sent
    fake.chunk_size = 1_000_000
    full = fake.sends(fake.raw)
    reports = queue.Queue()
    monkeypatch.setattr(log_text, "report_progress", lambda *args: reports.put(args))
    step = gate(fake)
    with ThreadPoolExecutor(1) as pool:
        last = pool.submit(read, len(full) - 1)
        for mb in (1, 2, 3):
            step()
            assert reports.get(timeout=5) == (mb * 1_000_000, None, f"downloaded {mb} MB")
        step()
        assert last.result(timeout=5) == full[-1:]
    assert reports.empty()
