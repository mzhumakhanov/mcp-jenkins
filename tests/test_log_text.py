# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
import os
import threading

import jenkins
import pytest
import requests

from mcp_jenkins_client import log_text
from mcp_jenkins_client.log_text import HEADER_BYTES, cache_dir, log_chunks

from log_helpers import copy_path, read


def header(path):
    return json.loads(path.read_bytes()[:HEADER_BYTES])


def key_requests(mock_client):
    return [c for c in mock_client.jenkins_request.call_args_list if c.args[0].url.endswith("/api/json")]


def test_first_read_downloads_and_saves_a_finished_copy(fake):
    fake.raw = b"a\nb\n"
    assert read() == fake.sends(fake.raw)
    [path] = cache_dir().glob("*.log")
    assert path == copy_path(fake)
    assert path.read_bytes()[HEADER_BYTES:] == fake.sends(fake.raw)
    assert header(path) == {"v": 1, "kind": "exact", "raw": 4, "margin": 0, "finished": True, "text": 6}
    assert list(cache_dir().glob("*.tmp-*")) == []


def test_finished_copy_needs_only_the_key_request(fake, mock_client):
    fake.raw = b"a\nb\n"
    read()
    os.utime(copy_path(fake), (0, 0))
    calls, keys = mock_client.jenkins_request.call_count, len(key_requests(mock_client))
    assert read() == fake.sends(fake.raw)
    assert copy_path(fake).stat().st_mtime > 0  # touched on read
    assert fake.starts == [0]
    assert mock_client.jenkins_request.call_count == calls + 1
    assert len(key_requests(mock_client)) == keys + 1


def test_running_build_appends_only_what_was_added(fake):
    fake.running, fake.raw = True, b"a\nb\n"
    assert read() == fake.sends(fake.raw)
    assert header(copy_path(fake))["finished"] is False
    fake.raw += b"c\n"
    assert read() == fake.sends(b"a\nb\nc\n")
    assert fake.starts == [0, 4]
    assert header(copy_path(fake))["raw"] == 6


def test_new_timestamp_never_reuses_a_copy(fake):
    fake.raw = b"a\nb\n"
    read()
    fake.timestamp += 1
    assert read() == fake.sends(fake.raw)
    assert fake.starts == [0, 0]


def test_shrunken_log_restarts_from_zero(fake):
    fake.running, fake.raw = True, b"0123456\n8\n"
    read()
    fake.raw = b"new\n"
    assert read() == fake.sends(b"new\n")
    assert fake.starts == [0, 10]
    path = copy_path(fake)
    assert path.read_bytes()[HEADER_BYTES:] == fake.sends(b"new\n")
    assert header(path)["raw"] == 4


def test_longer_copy_on_disk_is_kept(fake):
    fake.raw, fake.throttle = b"a\nb\n", threading.Event()
    longer = json.dumps({"v": 1, "kind": "exact", "raw": 6, "margin": 0, "finished": True})
    longer = longer.encode().ljust(HEADER_BYTES - 1) + b"\n" + fake.sends(b"a\nb\nc\n")
    with log_chunks("my-job", 1) as reader:
        copy_path(fake).write_bytes(longer)  # another process saved further meanwhile
        fake.throttle.set()
        assert b"".join(reader) == fake.sends(fake.raw)
    assert copy_path(fake).read_bytes() == longer
    assert list(cache_dir().glob("*.tmp-*")) == []


def test_failed_seed_leaves_no_temp_file(fake, monkeypatch):
    fake.running, fake.raw = True, b"a\nb\n"
    read()
    fake.raw += b"c\n"
    write = log_text._write_chunk

    def disk_full_on_seed(fh, data):
        if data == fake.sends(b"a\nb\n"):  # the copy's own text, written in when saving
            raise OSError(28, "No space left on device")
        write(fh, data)

    monkeypatch.setattr(log_text, "_write_chunk", disk_full_on_seed)
    directory = cache_dir()
    with pytest.raises(RuntimeError, match="log cache write failed"):
        read()
    assert list(directory.glob("*.tmp-*")) == []


def test_broken_stream_closes_the_response_and_leaves_no_temp_file(fake):
    fake.raw, fake.chunk_size, fake.fail_after = b"a\nb\n", 2, 2
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        read()
    assert fake.closed == 1
    assert list(cache_dir().iterdir()) == []


def test_length_framed_response_is_saved(fake):
    fake.raw, fake.framing = b"a\nb\n", "length"
    assert read() == fake.sends(fake.raw)
    assert header(copy_path(fake))["finished"] is True
    assert fake.closed == 1


def test_start_inside_the_downloaded_part_of_a_resume(fake):
    fake.running, fake.raw = True, b"a\nb\n"
    read()
    fake.raw += b"c\n"
    assert read(start=7) == fake.sends(fake.raw)[7:]  # the copy holds 6 bytes
    fake.raw += b"d\n"
    assert read(start=3) == fake.sends(fake.raw)[3:]  # straddles copy and download
    assert fake.starts == [0, 4, 6]


def test_poll_with_nothing_new_keeps_the_copy(fake):
    fake.running, fake.raw = True, b"a\nb\n"
    read()
    inode = copy_path(fake).stat().st_ino
    assert read() == fake.sends(fake.raw)
    assert copy_path(fake).stat().st_ino == inode  # not rewritten
    fake.running = False
    assert read() == fake.sends(fake.raw)
    assert header(copy_path(fake))["finished"] is True  # nothing new, but now complete
    assert fake.starts == [0, 4, 4]
    assert fake.closed == 3
    assert list(cache_dir().glob("*.tmp-*")) == []


def test_unframed_response_is_saved_as_an_estimate(fake):
    fake.raw, fake.framing = b"a\nb\n", "close"
    with log_chunks("my-job", 1) as reader:
        assert b"".join(reader) == fake.sends(fake.raw)
        assert reader.finished is False
    # Its end may be a silent truncation: kept like a broken stream's text.
    assert header(copy_path(fake))["kind"] == "estimate"
    assert list(cache_dir().glob("*.tmp-*")) == []


def test_deleted_build_raises_and_serves_no_copy(fake):
    fake.raw = b"a\nb\n"
    read()
    fake.deleted = True
    chunks = []
    with pytest.raises(jenkins.NotFoundException):
        with log_chunks("my-job", 1) as reader:
            chunks.extend(reader)
    assert chunks == []


def test_reader_from_offset(fake):
    fake.raw = b"a\nb\n"
    assert read(start=3) == b"b\r\n"  # from the download
    assert read(start=3) == b"b\r\n"  # from the local copy
    assert fake.starts == [0]


def test_length_and_finished(fake):
    fake.raw = b"a\nb\n"
    read()
    with log_chunks("my-job", 1) as reader:
        assert (reader.length, reader.finished) == (6, True)
