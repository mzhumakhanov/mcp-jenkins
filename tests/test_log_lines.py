# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import time

import pytest

from mcp_jenkins_client import log_lines
from mcp_jenkins_client.log_lines import iter_lines, utf8_boundary


def chunked(data, n):
    return [data[i:i + n] for i in range(0, len(data), n)]


def reference(data, max_bytes):
    out = []
    offset = 0
    parts = data.split(b"\n")
    for number, raw in enumerate(parts, 1):
        if number == len(parts) and not raw:
            break
        line = raw[:-1] if raw.endswith(b"\r") else raw
        start, k = 0, 1
        while len(line) > k * max_bytes:
            cut = utf8_boundary(line, k * max_bytes)
            out.append((number, offset + start, line[start:cut].decode("utf-8", "replace")))
            start, k = cut, k + 1
        out.append((number, offset + start, line[start:].decode("utf-8", "replace")))
        offset += len(raw) + 1
    return out


LOGS = [
    b"a\nbb\nccc\n",
    b"a\r\nbb\r\n",
    b"a\r\nbb\nc",
    "x✓y\n".encode() * 5,
    b"y" * 30 + b"\n",
]


@pytest.mark.parametrize("log", LOGS)
def test_matches_reference_for_every_chunk_size(monkeypatch, log):
    monkeypatch.setattr(log_lines, "MAX_LINE_BYTES", 8)
    for n in range(1, 10):
        assert list(iter_lines(chunked(log, n))) == reference(log, 8), n


def test_overlong_run_splits_at_fixed_positions(monkeypatch):
    monkeypatch.setattr(log_lines, "MAX_LINE_BYTES", 8)
    pieces = list(iter_lines([b"x" * 20 + b"\n"]))
    assert [p[1] for p in pieces] == [0, 8, 16]
    assert [len(p[2]) for p in pieces] == [8, 8, 4]
    assert {p[0] for p in pieces} == {1}


def test_run_of_exactly_max_ending_in_crlf_is_one_piece(monkeypatch):
    monkeypatch.setattr(log_lines, "MAX_LINE_BYTES", 8)
    one = list(iter_lines(chunked(b"x" * 8 + b"\r\n", 3)))
    two = list(iter_lines(chunked(b"x" * 16 + b"\r\n", 3)))
    assert len(one) == 1 and len(two) == 2
    assert "\r" not in one[-1][2] and "\r" not in two[-1][2]


def test_cut_moves_back_to_a_character_boundary(monkeypatch):
    monkeypatch.setattr(log_lines, "MAX_LINE_BYTES", 8)
    assert list(iter_lines(["xxxxxxx✓yy\n".encode()]))[0][2] == "xxxxxxx"


def test_start_offset_and_first_line():
    assert list(iter_lines([b"a\nb\n"], start_offset=100, first_line=7)) == [
        (7, 100, "a"),
        (8, 102, "b"),
    ]


def test_is_linear_time():
    chunk = (b"x" * 79 + b"\n") * (1024 * 1024 // 80)
    start = time.perf_counter()
    count = sum(1 for _ in iter_lines(chunk for _ in range(20)))
    assert count == 20 * (len(chunk) // 80)
    assert time.perf_counter() - start < 2
