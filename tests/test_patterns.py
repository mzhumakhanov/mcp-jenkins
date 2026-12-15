# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Patterns come from a model: a bad one must neither run for ever nor stop the process."""

import contextvars
import random
import re
import threading
import time

import pytest

from mcp_jenkins_client import patterns
from mcp_jenkins_client.patterns import Budget, Pattern, PatternTooExpensive
from mcp_jenkins_client.tools.jobs import search_jobs

RUNAWAY = "(a|aa)+$"
VICTIM = "a" * 60 + "b"


def test_runaway_pattern_ends_and_other_threads_run(monkeypatch):
    monkeypatch.setattr(patterns, "MATCH_SECONDS", 1.0)
    pauses, done = [], threading.Event()

    def tick():
        last = time.perf_counter()
        while not done.is_set():
            time.sleep(0.005)
            now = time.perf_counter()
            pauses.append(now - last)
            last = now

    ticker = threading.Thread(target=tick)
    ticker.start()
    started = time.perf_counter()
    try:
        with pytest.raises(PatternTooExpensive, match="pattern is too expensive"):
            Pattern(RUNAWAY).search(VICTIM)
    finally:
        done.set()
        ticker.join()
    assert time.perf_counter() - started < 2
    assert max(pauses) < 0.2


def test_budget_spans_many_matches(monkeypatch):
    """Matches that are each within the limit still end once their sum is too much."""
    monkeypatch.setattr(patterns, "MATCH_SECONDS", 60.0)
    slow = Pattern("(a|aa)+$")
    text = next(t for t in ("a" * n + "b" for n in range(20, 40)) if _seconds(slow, t) > 0.02)
    once = _seconds(slow, text)

    def run():
        patterns.budget.set(Budget(once * 4))
        for count in range(100):
            try:
                slow.search(text)
            except PatternTooExpensive:
                return count
        return None

    assert 1 <= contextvars.copy_context().run(run) <= 12


def _seconds(pattern, text):
    started = time.perf_counter()
    pattern.search(text)
    return time.perf_counter() - started


def test_budget_never_starts_a_match_once_used_up():
    def run():
        patterns.budget.set(Budget(0))
        with pytest.raises(PatternTooExpensive):
            Pattern("x").search("x")

    contextvars.copy_context().run(run)


def test_at_most_four_slow_matches_at_once():
    running, highest, lock = 0, 0, threading.Lock()

    class Counting:
        def search(self, text, timeout, concurrent):
            nonlocal running, highest
            if not concurrent:
                raise TimeoutError  # every quick try is too short
            with lock:
                running += 1
                highest = max(highest, running)
            time.sleep(0.05)
            with lock:
                running -= 1

    pattern = Pattern("x")
    pattern._compiled = Counting()
    threads = [threading.Thread(target=pattern.search, args=("x",)) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert highest == 4


def test_searches_at_once_share_the_time_and_do_not_multiply_it():
    """Giving up the interpreter lock on every line made four searches 80 times slower than one."""
    line, pattern = "12:00:00 INFO build step completed, nothing to report", Pattern("ERR[0-9]+")

    def scan():
        for _ in range(20_000):
            pattern.search(line)

    def timed(count):
        threads = [threading.Thread(target=scan) for _ in range(count)]
        started = time.perf_counter()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return time.perf_counter() - started

    assert timed(4) < 4 * timed(1) * 4


SAME = [
    "error", "err.r", "^ERROR", "ERROR$", ".*error.*", r"\bfoo\b", "(?i)ſ", "ſ", "K", "^$", "ошибка", "É",
    r"(?P<kind>error|warn)\w*: (?P<what>\S+)", r"foo(?!bar)", r"(?<=step )\d+", r"(\w)\1", r"\d{3,5}",
    "[A-Z_]+", r"[^\x00-\x7f]", r"\s+$", "a|b|", "x*", r"error \d+$", r"(?s)a.b", r"\Aerror", r"error\Z",
    r"(a)?(?(1)b|c)", "[]x]", "[^]]", r"[\w.-]+@", "(?:ab)+?c", r"\.o: ",
]


@pytest.mark.parametrize("ignore_case", [True, False])
def test_same_lines_as_re(ignore_case):
    rng = random.Random(3)
    words = ["error", "ERROR", "Error:", "foo", "foobar", "step 12", "ошибка", "ОШИБКА", "é", "É", "ſ", "K",
             "warn: x", "", " ", "\t", "a", "ab", "abc", "ac", "12345", "x]", "main.o: ", "me@host", "a\x0bb"]
    lines = ["".join(rng.choice(words) + rng.choice(["", " "]) for _ in range(rng.randint(0, 6)))
             for _ in range(2000)]
    for expression in SAME:
        old = re.compile(expression, re.IGNORECASE if ignore_case else 0)
        new = Pattern(expression, ignore_case)
        assert [new.search(line) for line in lines] == [bool(old.search(line)) for line in lines], expression


def test_bad_expression_raises_re_error():
    with pytest.raises(re.error, match="."):
        Pattern("(")


def test_search_jobs_runaway_pattern(mock_client, monkeypatch):
    monkeypatch.setattr(patterns, "MATCH_SECONDS", 0.2)
    mock_client.get_all_jobs.return_value = [{"name": VICTIM}]
    with pytest.raises(PatternTooExpensive):
        search_jobs(RUNAWAY)
