# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import os
import stat
import threading
from contextlib import ExitStack
from pathlib import Path

import pytest

from mcp_jenkins_client import log_text
from mcp_jenkins_client.log_text import cache_dir, evict, log_chunks

from log_helpers import copy_path, read

DAY = 24 * 3600
NOW = 1_000_000_000
BIG = (b"x" * 99 + b"\n") * 11_000  # 1.1 MB


def files(directory, ages):
    """Creates ``{name: (size, age in seconds)}`` in ``directory``, aged from ``NOW``."""
    for name, (size, age) in ages.items():
        (directory / name).write_bytes(b"x" * size)
        os.utime(directory / name, (NOW - age, NOW - age))


def names(directory):
    return sorted(p.name for p in directory.iterdir())


def test_cache_dir_is_private(fake, tmp_path):
    path = tmp_path / "mcp-jenkins-client" / "logs"
    path.mkdir(parents=True, mode=0o755)
    assert cache_dir() == path
    assert stat.S_IMODE(path.stat().st_mode) == 0o700


def test_cache_dir_owned_by_someone_else_disables_the_cache(fake, monkeypatch):
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    assert cache_dir() is None


def test_cache_off_writes_nothing_and_stops_early(fake, monkeypatch, tmp_path):
    monkeypatch.setenv("JENKINS_LOG_CACHE_MB", "0")
    fake.raw = BIG
    with log_chunks("my-job", 1) as reader:
        assert next(iter(reader)) == fake.sends(BIG)[:fake.chunk_size]
    assert list(tmp_path.iterdir()) == []
    assert fake.bytes_sent < len(fake.sends(BIG))
    assert fake.closed == 1


def test_evict_expires_old_copies_and_stale_temp_files(tmp_path):
    files(tmp_path, {"old.log": (1, 8 * DAY), "recent.log": (1, 6 * DAY),
                     "a.tmp-1-aa": (1, 2 * 3600), "b.tmp-1-bb": (1, 30 * 60)})
    evict(tmp_path, cap_bytes=1000, now=NOW)
    assert names(tmp_path) == ["b.tmp-1-bb", "recent.log"]


def test_evict_removes_oldest_past_the_cap(tmp_path):
    files(tmp_path, {"oldest.log": (100, 3), "older.log": (100, 2), "newest.log": (100, 1)})
    evict(tmp_path, cap_bytes=250, now=NOW)
    assert names(tmp_path) == ["newest.log", "older.log"]


def test_a_save_runs_eviction(fake):
    files(cache_dir(), {"stale.log": (1, NOW)})
    fake.raw = b"a\n"
    read()
    assert list(cache_dir().glob("*.log")) == [copy_path(fake)]


def test_copy_larger_than_the_cap_is_served_not_kept(fake, monkeypatch):
    monkeypatch.setenv("JENKINS_LOG_CACHE_MB", "1")
    fake.raw = BIG
    assert read() == fake.sends(BIG)
    assert list(cache_dir().iterdir()) == []


def test_cache_setup_error_goes_to_stderr_and_reads_still_work(fake, monkeypatch, tmp_path, capsys):
    (tmp_path / "file").write_bytes(b"")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "file"))  # not a directory
    fake.raw = b"a\nb\n"
    assert read() == fake.sends(fake.raw)
    out, err = capsys.readouterr()
    assert out == ""
    assert err.count("\n") == 1 and "log cache" in err


def test_failed_replace_skips_the_save(fake, monkeypatch):
    def target_open_elsewhere(src, dst):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(os, "replace", target_open_elsewhere)
    fake.raw = b"a\nb\n"
    assert read() == fake.sends(fake.raw)
    assert list(cache_dir().iterdir()) == []


def test_failed_unlink_does_not_fail_the_reader(fake, monkeypatch):
    fake.running, fake.raw = True, b"0123456\n8\n"
    read()

    def file_open_elsewhere(*args, **kwargs):  # Windows: open in another process
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(Path, "unlink", file_open_elsewhere)
    monkeypatch.setattr(os, "replace", file_open_elsewhere)
    fake.raw = b"new\n"  # replaced: the old copy cannot be removed
    assert read() == fake.sends(fake.raw)
    fake.raw += b"abcdefghij\n"  # past the old copy's length: its text is never served
    assert read() == fake.sends(fake.raw)


def test_failed_temp_file_creation_fails_once_then_reads_uncached(fake, monkeypatch):
    def quota_exceeded_on_create(file, mode="r", *args, **kwargs):
        if "x" in mode:
            raise OSError(122, "Disk quota exceeded")
        return open(file, mode, *args, **kwargs)

    monkeypatch.setattr(log_text, "open", quota_exceeded_on_create, raising=False)
    fake.raw = b"a\nb\n"
    directory = cache_dir()
    with pytest.raises(RuntimeError, match="log cache write failed"):
        read()
    assert read() == fake.sends(fake.raw)
    assert list(directory.iterdir()) == []


def test_write_failure_fails_readers_once_then_reads_uncached(fake, monkeypatch, capsys):
    fake.raw, fake.chunk_size, fake.throttle = b"a\n" * 100, 20, threading.Event()
    write, written = log_text._write_chunk, []

    def disk_full_after_one_chunk(fh, data):
        if written:
            raise OSError(28, "No space left on device")
        written.append(data)
        write(fh, data)

    monkeypatch.setattr(log_text, "_write_chunk", disk_full_after_one_chunk)
    directory = cache_dir()
    with ExitStack() as stack:
        readers = [stack.enter_context(log_chunks("my-job", 1)) for _ in range(2)]
        fake.throttle.set()  # both readers follow the download before it fails
        for reader in readers:
            with pytest.raises(RuntimeError, match="log cache write failed"):
                b"".join(reader)
    assert read() == fake.sends(fake.raw)
    assert list(directory.iterdir()) == []
    assert fake.starts == [0, 0]
    assert capsys.readouterr().err.count("\n") == 1


def test_failed_thread_start_leaves_no_temp_file(fake, monkeypatch):
    def no_threads(thread):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, "start", no_threads)
    fake.raw = b"a\n"
    with pytest.raises(RuntimeError, match="can't start new thread"):
        read()
    assert list(cache_dir().iterdir()) == []


def test_copy_removed_under_a_download_fails_a_joining_reader_cleanly(fake):
    fake.running, fake.raw = True, b"a\nb\n"
    read()
    fake.raw, fake.throttle = fake.raw + b"c\n", threading.Event()
    with log_chunks("my-job", 1) as first:
        copy_path(fake).unlink()  # evicted by another process
        with log_chunks("my-job", 1) as joining:
            fake.throttle.set()
            with pytest.raises(RuntimeError, match="log cache copy was removed; retry"):
                b"".join(joining)
        assert b"".join(first) == fake.sends(fake.raw)


def test_cache_comes_back_after_ten_minutes(fake, monkeypatch, tmp_path):
    """One full disk must not turn the cache off for good in a server that runs for months."""
    now = [1000.0]
    monkeypatch.setattr(log_text, "_now", lambda: now[0])
    with monkeypatch.context() as broken:
        broken.setenv("XDG_CACHE_HOME", str(tmp_path / "file" / "below"))
        (tmp_path / "file").write_text("not a directory")
        assert log_text.cache_dir() is None
    assert log_text.cache_dir() is None
    now[0] += 601
    assert log_text.cache_dir() is not None
