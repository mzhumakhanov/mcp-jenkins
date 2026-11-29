# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
import random
import re
import time

import pytest

from mcp_jenkins_client import log_search
from mcp_jenkins_client.log_lines import MAX_LINE_BYTES
from mcp_jenkins_client.log_search import literal_words, search
from mcp_jenkins_client.log_text import HEADER_BYTES
from mcp_jenkins_client.tools.builds import search_build_console

from log_helpers import copy_path


def find(pattern, **options):
    """``search`` with the tool's defaults."""
    defaults = {"context_lines": 2, "max_matches": 50, "ignore_case": True,
                "from_offset": 0, "count_all": False}
    return search("my-job", 1, pattern, **{**defaults, **options})


LOG = (
    b"starting build\n"
    b"step one ok\n"
    b"ERROR: could not find module\n"
    b"stack line a\n"
    b"stack line b\n"
    b"step two ok\n"
    b"error: second failure\n"
    b"done\n"
)

HUNDRED_ERRORS = b"".join(b"error %d\n" % i for i in range(100))


def test_finds_matches_with_context(fake):
    fake.raw = LOG
    result = find("error")
    assert result["total_matches"] == 2
    first = result["matches"][0]
    assert first["line_number"] == 3
    assert first["line"] == "ERROR: could not find module"
    assert first["before"] == ["starting build", "step one ok"]
    assert first["after"] == ["stack line a", "stack line b"]


def test_case_sensitive(fake):
    fake.raw = LOG
    assert find("ERROR", ignore_case=False)["total_matches"] == 1


def test_no_matches(fake):
    fake.raw = LOG
    result = find("nope")
    assert (result["total_matches"], result["matches"], result["lines_scanned"]) == (0, [], 8)
    assert result["scanned_all"] is True
    assert result["next_offset"] == len(fake.sends(LOG))


def test_max_matches_caps_the_matches_returned(fake):
    fake.raw = HUNDRED_ERRORS
    result = find("error", max_matches=5, context_lines=0)
    assert result["returned"] == 5
    assert [m["line_number"] for m in result["matches"]] == [1, 2, 3, 4, 5]


def test_count_all_gives_the_exact_total(fake):
    fake.raw = HUNDRED_ERRORS
    result = find("error", max_matches=5, count_all=True)
    assert (result["returned"], result["total_matches"]) == (5, 100)
    assert result["truncated"] is True
    assert result["scanned_all"] is True


def test_total_matches_is_at_least_when_stopped_early(fake):
    fake.raw = HUNDRED_ERRORS
    result = find("error", max_matches=5)
    assert result["scanned_all"] is False
    assert 5 <= result["total_matches"] < 100
    assert result["matches"][-1]["after"] == ["error 5", "error 6"]
    assert find("error", max_matches=5, context_lines=0)["truncated"] is True


def test_from_offset_pages_every_match_exactly_once(fake):
    # 30 matches, 20 of them adjacent, so after-context lines are matches too
    hits = set(range(0, 20)) | set(range(40, 50))
    fake.raw = b"".join((b"error %d\n" if i in hits else b"ok %d\n") % i for i in range(60))
    offsets, from_offset = [], 0
    for _ in range(100):
        result = find("error", max_matches=7, from_offset=from_offset)
        offsets += [m["byte_offset"] for m in result["matches"]]
        if result["scanned_all"]:
            break
        from_offset = result["next_offset"]
    text = fake.sends(fake.raw)
    assert offsets == sorted(set(offsets))
    assert offsets == [text.index(b"error %d\r" % i) for i in sorted(hits)]


def test_running_build_pages_from_its_unfinished_last_line(fake):
    """The line may still complete into a match, so the next page must re-scan it."""
    fake.running, fake.raw = True, b"ok 1\nok 2\nbuilding: ER"
    first = find("error")
    assert (first["matches"], first["scanned_all"]) == ([], True)
    assert first["next_offset"] == fake.sends(fake.raw).index(b"building")
    fake.raw += b"ROR: link failed\n"
    second = find("error", from_offset=first["next_offset"])
    assert [(m["line_number"], m["line"]) for m in second["matches"]] == [
        (3, "building: ERROR: link failed")]


def test_absolute_line_numbers_from_an_offset(fake):
    fake.raw = b"".join(b"line %d\n" % i for i in range(1, 11)).replace(b"line 8", b"ERROR 8")
    result = find("error", from_offset=fake.sends(fake.raw).index(b"ERROR 8"))
    [match] = result["matches"]
    assert match["line_number"] == 8
    assert match["before"] == ["line 6", "line 7"]  # before from_offset
    assert match["after"] == ["line 9", "line 10"]
    assert result["lines_scanned"] == 10


def test_invalid_regex_raises_before_any_request(fake, mock_client):
    fake.raw = LOG
    with pytest.raises(re.error):
        search_build_console("my-job", 1, "(")
    assert fake.starts == []
    assert mock_client.jenkins_request.call_count == 0


def test_ten_megabyte_line(fake):
    fake.raw = b"start\n" + b"A" * (10 * 1024 * 1024) + b"\nERROR: after the blob\n"
    fake.chunk_size = 1 << 20
    text = fake.sends(fake.raw)
    pieces = find("^A", context_lines=0, max_matches=200)["matches"]
    assert pieces
    for k, piece in enumerate(pieces):
        assert piece["line_number"] == 2
        assert piece["byte_offset"] == len(b"start\r\n") + k * MAX_LINE_BYTES
        assert len(piece["line"]) <= 2000
        assert text[piece["byte_offset"]:].startswith(piece["line"].encode())
    [after] = find("^ERROR", context_lines=0)["matches"]
    assert (after["line_number"], after["byte_offset"]) == (3, text.index(b"ERROR"))


def test_context_lines_are_clipped(fake):
    """Context lines must be clipped too, or one huge line blows the response."""
    fake.raw = b"x" * 400_000 + b"\nERROR here\n" + b"y" * 400_000 + b"\n"
    match = find("ERROR", context_lines=1)["matches"][0]
    assert all(len(x) <= 2000 for x in match["before"] + match["after"])


def test_char_budget_bounds_the_result(fake):
    """A pattern matching every line must not produce an unbounded payload."""
    fake.raw = b"".join(b"error %d %s\n" % (i, b"z" * 1900) for i in range(200))
    result = find("error", max_matches=200, context_lines=5)
    assert len(json.dumps(result)) < 400_000


def test_literal_words():
    assert literal_words("error|FAILED|traceback") == [b"error", b"FAILED", b"traceback"]
    assert literal_words("exit code 1|ERROR: script returned") == [
        b"exit code 1", b"ERROR: script returned"]
    for bad in ("err.r", "^ERROR", "a||b", "ошибка", ""):
        assert literal_words(bad) is None
    for meta in ".^$*+?{}[]\\()":
        assert literal_words(f"a{meta}b") is None


def test_fast_path_equals_regex_path(fake, monkeypatch):
    rng = random.Random(8)
    tokens = [b"error", b"FAILED", b"traceback", b"exit code 1", b"ERROR: script returned",
              b"warn", b"ok", b"step", b"done", b"nothing-here"]
    fake.raw = b"".join(b"%d %s %s\n" % (i, rng.choice(tokens), b"x" * rng.randrange(40))
                        for i in range(2000))
    # re.IGNORECASE folds ſ to s, which bytes.lower() does not: the fast path must
    # fall back to the regex on such lines.
    fake.raw += b"\xc5\xbftep ok\n"
    text = fake.sends(fake.raw)
    words = [t.decode() for t in tokens]
    patterns = [rng.choice(words) for _ in range(23)]
    patterns += ["|".join(rng.sample(words, rng.randrange(2, 5))) for _ in range(23)]
    patterns += ["step", "step|ok", "warn|step", "done|step"]
    real = log_search.literal_words
    for pattern in patterns:
        options = dict(context_lines=rng.randrange(4), max_matches=rng.randrange(1, 30),
                       ignore_case=rng.choice((True, False)),
                       from_offset=rng.choice((0, len(text) // 2, len(text) + 10)),
                       count_all=rng.choice((True, False)))
        fast = find(pattern, **options)
        monkeypatch.setattr(log_search, "literal_words", lambda p: None)
        slow = find(pattern, **options)
        monkeypatch.setattr(log_search, "literal_words", real)
        assert fast == slow, (pattern, options)


def test_fast_path_speed(fake, monkeypatch):
    line = b"2026-11-29 12:00:00 INFO build step completed successfully, nothing to report\n"
    raw = line * (20 * 1024 * 1024 // len(line)) + b"ERROR: script returned exit code 1\n"
    text = fake.sends(raw)
    header = json.dumps({"v": 1, "kind": "exact", "raw": len(raw), "margin": 0,
                         "finished": True, "text": len(text)}).encode().ljust(HEADER_BYTES - 1) + b"\n"
    copy_path(fake).write_bytes(header + text)
    began = time.monotonic()
    result = find("error|FAILED|traceback", context_lines=0)
    fast = time.monotonic() - began
    assert fake.starts == []  # served from the local copy, no download
    assert result["total_matches"] == 1
    # Machine-relative: time the regex path on the same copy, forced as in the equality test.
    monkeypatch.setattr(log_search, "literal_words", lambda p: None)
    began = time.monotonic()
    find("error|FAILED|traceback", context_lines=0)
    slow = time.monotonic() - began
    assert fast < slow, f"fast path {fast:.2f} s vs regex path {slow:.2f} s on 20 MB"
