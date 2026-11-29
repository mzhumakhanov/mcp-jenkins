# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""The download stops when its last reader leaves and resumes by overlap matching."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
import requests

from mcp_jenkins_client import log_text
from mcp_jenkins_client.log_text import HEADER_BYTES, log_chunks, lower_bound
from mcp_jenkins_client.tools.builds import search_build_console

from log_helpers import copy_path, read, take

OVERLAP = 72 * 1024
SLOW = SimpleNamespace(wait=lambda: time.sleep(0.001))  # a slow link: a chunk per ms


def lines(n=10_000, eol=lambda i: b"\n", mark=lambda i: b""):
    return b"".join(b"step %05d: compiling%s module%s" % (i, mark(i), eol(i)) for i in range(n))


LOGS = {  # 10 000 lines, ~300 KB: 4 KB fake chunks do not decide outcomes
    "lf": lines(),
    "crlf": lines(eol=lambda i: b"\r\n"),
    "mixed": lines(eol=lambda i: b"\r\n" if i % 3 else b"\n"),
    "invalid": lines(mark=lambda i: b" \xff\xe2\x9c" if i % 5 == 0 else b" \xe2\x9c\x93"),
}
PERIOD = b"".join(b"retry %02d: waiting for an executor\n" % i for i in range(30))  # ~1 KB


def upto(raw, n):
    """``raw`` cut at the first line end at or after ``n``."""
    return raw[:raw.index(b"\n", n) + 1]


def header(fake):
    return json.loads(copy_path(fake).read_bytes()[:HEADER_BYTES])


def copy_text(fake):
    return copy_path(fake).read_bytes()[HEADER_BYTES:][:header(fake)["text"]]


def settle():
    """Waits until every download has stopped and saved."""
    for download in list(log_text._downloads.values()):
        with download.cond:
            assert download.cond.wait_for(lambda: download.done, timeout=5)


def stop_after(fake, n):
    """Reads ``n`` bytes over a slow link and leaves: the download stops early."""
    fake.throttle = SLOW
    with log_chunks("my-job", 1) as reader:
        text = take(reader, n)
    settle()
    fake.throttle = None
    return text


def wait_until(condition):
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline
        time.sleep(0.001)


def search(pattern, **kwargs):
    return json.loads(search_build_console(job_name="my-job", build_number=1, pattern=pattern, **kwargs))


def test_first_match_downloads_only_up_to_it(fake):
    fake.raw = LOGS["lf"].replace(b"step 04000: compiling", b"step 04000: ERROR")
    fake.throttle = SLOW
    [match] = search("ERROR", max_matches=1)["matches"]
    assert match["line_number"] == 4001
    settle()
    assert fake.bytes_sent < 0.6 * len(fake.sends(fake.raw))
    assert header(fake)["kind"] == "estimate"


@pytest.mark.parametrize("name", sorted(LOGS))
def test_resume_joins_to_a_fresh_download(fake, name):
    fake.raw = LOGS[name]
    full = fake.sends(fake.raw)
    stop_after(fake, len(full) * 4 // 10)
    bound = header(fake)["raw"]
    assert header(fake)["kind"] == "estimate" and len(copy_text(fake)) < len(full) // 2
    assert search("step 09999", count_all=True)["total_matches"] == 1
    assert copy_text(fake) == full
    assert header(fake)["finished"] is True
    assert fake.starts == [0, max(0, bound - OVERLAP)]


def test_estimate_counts_the_whole_download(fake):
    raw = LOGS["invalid"]
    fake.running, fake.raw = True, upto(raw, 100_000)
    read()
    r, old = len(fake.raw), len(copy_text(fake))
    assert (header(fake)["kind"], header(fake)["raw"]) == ("exact", r)
    fake.running, fake.raw = False, raw
    stop_after(fake, old + 100_000)
    new = copy_text(fake)[old:]
    continuation = len(new) - len(new.translate(None, bytes(range(0x80, 0xC0))))
    expected = lower_bound(r, len(new), continuation, new.count(b"\r\n"))
    assert (header(fake)["raw"], header(fake)["margin"]) == expected
    assert fake.starts == [0, r]


def test_short_download_from_an_exact_copy_resumes_without_a_fallback(fake):
    raw = LOGS["mixed"]
    fake.running, fake.raw = True, upto(raw, 200_000)
    read()
    r, old = len(fake.raw), len(copy_text(fake))
    fake.running, fake.raw = False, raw
    stop_after(fake, old + 1)  # a few KB past the exact end: the next overlap starts before it
    start = header(fake)["raw"] - OVERLAP
    assert start < r
    assert read() == fake.sends(raw)
    assert fake.starts == [0, r, start]


def test_cp1251_with_repeated_blocks_never_loses_text(fake):
    block = b"".join(("Сборка %03d: ошибка компиляции\n" % i).encode("cp1251") for i in range(800))
    fake.raw, fake.charset = block * 10, "cp1251"  # a 24 KB block, ten times
    full = fake.sends(fake.raw)
    stop_after(fake, len(full) * 4 // 10)
    assert read() == full
    assert copy_text(fake) == full


def test_repetitive_log_uses_the_64kb_needle(fake):
    unique = upto(LOGS["lf"], 150_000)
    fake.raw = unique + PERIOD * 200
    full = fake.sends(fake.raw)
    stop_after(fake, len(fake.sends(unique)) + 20_000)  # the copy ends 20-30 KB into the repeats
    bound, margin = header(fake)["raw"], header(fake)["margin"]
    start = max(0, bound - OVERLAP)
    window = fake.sends(fake.raw[start:])[:margin + OVERLAP]
    assert window.count(copy_text(fake)[-4096:]) > 1  # the 4 KB needle is ambiguous
    assert read() == full
    assert copy_text(fake) == full
    assert fake.starts == [0, start]  # matched within the same response


def test_ambiguous_match_falls_back_to_a_checked_download_from_zero(fake):
    fake.raw = PERIOD * 300
    full = fake.sends(fake.raw)
    stop_after(fake, len(full) * 4 // 10)
    start = max(0, header(fake)["raw"] - OVERLAP)
    with log_chunks("my-job", 1) as reader:
        [download] = log_text._downloads.values()
        chunks = iter(reader)
        head = next(chunks)  # from the copy; the reader holds its position meanwhile
        with download.cond:
            assert download.cond.wait_for(lambda: download.published == len(full), timeout=5)
        assert head + b"".join(chunks) == full
    assert fake.starts == [0, start, 0]
    assert copy_text(fake) == full


def test_start_past_end_response_is_treated_as_from_zero(fake):
    fake.raw = LOGS["lf"]
    full = fake.sends(fake.raw)
    stop_after(fake, len(full) // 2)
    data, old = copy_path(fake).read_bytes(), header(fake)
    bound = len(fake.raw) + OVERLAP + 1000  # a start past the end: answered from byte 0
    copy_path(fake).write_bytes(
        log_text._header("estimate", bound, old["margin"], False, old["text"]) + data[HEADER_BYTES:]
    )
    assert read() == full
    assert fake.starts == [0, bound - OVERLAP]  # that answer was used, no second request


def test_replaced_log_fails_readers_and_discards_the_copy(fake):
    fake.raw = LOGS["lf"]
    stop_after(fake, len(fake.sends(fake.raw)) // 2)
    fake.raw = LOGS["lf"].replace(b"compiling", b"linking  ")  # same length, other text
    with pytest.raises(RuntimeError, match="replaced"):
        read()
    assert not copy_path(fake).exists()
    assert read() == fake.sends(fake.raw)  # the next call starts fresh
    assert fake.starts[2:] == [0, 0]


def test_non_ascii_unfinished_line_makes_an_estimate(fake):
    done = upto(LOGS["lf"], 200_000)
    fake.running, fake.raw = True, done + "сборка".encode()
    assert read() == fake.sends(fake.raw)  # the reader sees the unfinished line
    assert header(fake)["kind"] == "estimate"
    assert copy_text(fake) == fake.sends(done)
    fake.raw += " готова\n".encode()
    assert read() == fake.sends(fake.raw)
    assert copy_text(fake) == fake.sends(fake.raw)


def test_ascii_unfinished_line_stays_exact(fake):
    done = upto(LOGS["lf"], 200_000)
    fake.running, fake.raw = True, done + b"step 99999: compil"
    assert read() == fake.sends(fake.raw)
    assert (header(fake)["kind"], header(fake)["raw"]) == ("exact", len(done))
    assert copy_text(fake) == fake.sends(done)
    # the saved file holds only the kept text: the cut-off tail goes once readers leave
    wait_until(lambda: copy_path(fake).stat().st_size == HEADER_BYTES + len(fake.sends(done)))
    fake.raw += b"ing module\n"
    assert read() == fake.sends(fake.raw)
    assert copy_text(fake) == fake.sends(fake.raw)
    assert fake.starts == [0, len(done)]


def test_broken_stream_keeps_its_prefix_and_resumes(fake):
    fake.raw = LOGS["mixed"]
    full = fake.sends(fake.raw)
    fake.fail_after = len(full) * 4 // 10
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        read()
    bound, copy = header(fake)["raw"], copy_text(fake)
    assert header(fake)["kind"] == "estimate"
    assert full.startswith(copy) and copy.endswith(b"\n") and len(copy) > len(full) // 3
    fake.fail_after = None
    assert read() == full
    assert fake.starts == [0, max(0, bound - OVERLAP)]


def test_broken_stream_before_the_overlap_keeps_the_old_header(fake):
    fake.raw = LOGS["lf"]
    stop_after(fake, len(fake.sends(fake.raw)) * 4 // 10)
    before = copy_path(fake).read_bytes()
    fake.fail_after = 10_000  # inside the overlap window, before any match
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        read()
    assert copy_path(fake).read_bytes() == before
    assert fake.starts == [0, max(0, header(fake)["raw"] - OVERLAP)]  # no from-0 attempt
    fake.fail_after = None
    assert read() == fake.sends(fake.raw)


def test_broken_stream_during_the_from_zero_check_keeps_the_old_header(fake):
    fake.raw = PERIOD * 3000
    stop_after(fake, len(fake.sends(fake.raw)) * 4 // 10)
    before = copy_path(fake).read_bytes()
    fake.fail_after = 500_000  # past the overlap window, inside the from-0 skip
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        read()
    assert copy_path(fake).read_bytes() == before
    fake.fail_after = None
    assert read() == fake.sends(fake.raw)


def test_a_base_exception_in_the_download_reaches_its_readers(fake):
    class Abort(BaseException):
        pass

    def abort():
        raise Abort

    fake.raw, fake.throttle = LOGS["lf"], SimpleNamespace(wait=abort)
    with pytest.raises(Abort):
        read()


def test_parallel_readers_stop_at_the_furthest_need(fake):
    fake.raw, fake.throttle = LOGS["lf"], SLOW
    full = fake.sends(fake.raw)
    near_n, far_n = len(full) * 3 // 10, len(full) * 8 // 10
    with ThreadPoolExecutor(2) as pool:
        with log_chunks("my-job", 1) as far:
            with log_chunks("my-job", 1) as near:
                near_text, far_text = pool.submit(take, near, near_n), pool.submit(take, far, far_n)
                assert near_text.result(timeout=5) == full[:len(near_text.result())]
                assert not far_text.done()  # the near reader answered first
                assert fake.bytes_sent < len(full) // 2
            assert far_text.result(timeout=5) == full[:len(far_text.result())]
    settle()
    assert far_n <= fake.bytes_sent < len(full) * 9 // 10
    assert fake.starts == [0]


def test_reader_joining_during_the_stop_is_served(fake):
    fake.raw, fake.chunk_size = LOGS["lf"][:1000], 100
    full = fake.sends(fake.raw)
    barrier = fake.throttle = threading.Barrier(2, timeout=5)
    with log_chunks("my-job", 1) as first:
        chunks = iter(first)
        barrier.wait()
        assert next(chunks) == full[:100]
        wait_until(lambda: barrier.n_waiting)  # the download asks for its next chunk
    # The last reader left; the download stops after that chunk, unless one joins first.
    with ThreadPoolExecutor(1) as pool, log_chunks("my-job", 1) as joining:
        whole = pool.submit(b"".join, joining)
        while not whole.done():
            barrier.wait() if barrier.n_waiting else time.sleep(0.001)
        assert whole.result() == full
    assert fake.starts == [0]


def test_reader_arriving_after_the_stop_waits_for_the_save(fake, monkeypatch):
    fake.raw, fake.chunk_size = LOGS["lf"][:1000], 100
    full = fake.sends(fake.raw)
    saving, release, make_header = threading.Event(), threading.Event(), log_text._header

    def slow_save(*args):
        saving.set()
        assert release.wait(5)
        return make_header(*args)

    monkeypatch.setattr(log_text, "_header", slow_save)
    barrier = fake.throttle = threading.Barrier(2, timeout=5)
    with log_chunks("my-job", 1) as first:
        barrier.wait()
        assert next(iter(first)) == full[:100]
        wait_until(lambda: barrier.n_waiting)
    barrier.wait()  # one more chunk: no reader left, so the download stops and saves
    assert saving.wait(5)
    fake.throttle = None
    threading.Timer(0.2, release.set).start()
    assert read() == full  # found the stopped download, waited for its save, resumed
    assert fake.starts == [0, 0]
