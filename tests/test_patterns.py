# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Patterns come from a model: a bad one must neither run for ever nor stop the process."""

import contextvars
import random
import pathlib
import re
import subprocess
import sys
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


def in_new_call(function, seconds=patterns.CALL_SECONDS):
    """Run it as ``server.tool`` runs a tool: with a budget of its own."""
    def run():
        patterns.budget.set(Budget(seconds))
        return function()

    return contextvars.copy_context().run(run)


def test_budget_spans_many_matches():
    """Matches that are each within the limit still end once their sum is too much."""
    slow = Pattern("(a|aa)+$")
    text = next(t for t in ("a" * n + "b" for n in range(15, 40)) if _seconds(slow, t) > 0.005)

    def run():
        for count in range(10_000):
            try:
                slow.search(text)
            except PatternTooExpensive:
                return count
        return None

    assert 1 <= in_new_call(run, _seconds(slow, text) * 200) < 1000


def _seconds(pattern, text):
    started = time.perf_counter()
    pattern.search(text)
    return time.perf_counter() - started


def test_waiting_is_not_charged():
    """With other users searching, a call waits for its turn again and again. That is not its pattern's fault."""
    done = threading.Event()

    def busy():
        while not done.is_set():
            sum(range(1000))

    others = [threading.Thread(target=busy) for _ in range(4)]
    for thread in others:
        thread.start()
    line, pattern = "12:00:00 INFO build step completed, nothing to report", Pattern("ERR[0-9]+")

    def run():
        started = time.perf_counter()
        for _ in range(100_000):
            pattern.search(line)
        return time.perf_counter() - started

    try:
        waited = in_new_call(run, 0.6)
    finally:
        done.set()
        for thread in others:
            thread.join()
    assert waited > 0.6  # longer than the whole budget, and yet it went through


@pytest.mark.parametrize("expression", [
    "(?:a{1000}){1000}", "(?:(?:a{100}){100}){1000}", "(a{2,1000}b){1000,}", "((((a{99}){99}){99}))", "(?:[)]a{999}){999}",
    "|".join(str(n) for n in range(30_000)), "[a-z]{6000}", "a{100000}",
    # the count does not follow its group directly
    "(?x)(?:a{2500}) {2500}", "(?:a{3000})(?#x){3000}", "(?x)(?:a{2500}) # )\n{2500}",
    "(?:a{900}|b)(?=(?:c{900}){9})", "(?:(a{90})?(?(1)b{90}|c)){90}", "(?:a{90}?){90}?",
])
def test_pattern_that_would_fill_the_memory_is_refused(expression):
    started = time.perf_counter()
    with pytest.raises(PatternTooExpensive, match="too big"):
        Pattern(expression)
    assert time.perf_counter() - started < 0.5


@pytest.mark.parametrize("expression", [
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}", "[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", r"(\d{1,3}\.){3}\d{1,3}:\d{1,5}",
    "a{1000}b{1000}c{1000}", r"x\{1000000}", "[{]9999999}", "a{,5}", "{", "(?:a{2}){3}", "a{0}",
])
def test_ordinary_counts_are_fine(expression):
    assert Pattern(expression).search("") in (True, False)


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


@pytest.mark.parametrize("expression", ["(", "a**", "[z-a]", "(?P<n>a)(?P<n>b)", r"\p{L}"])
def test_bad_expression_raises_the_error_of_re(expression):
    with pytest.raises(re.error) as old:
        re.compile(expression)
    with pytest.raises(re.error) as new:
        Pattern(expression)
    assert str(new.value) == str(old.value)


@pytest.mark.parametrize("expression", ["my{d}-job", "foo{e}", "foo{e<=1}", "(?:foo){i}", "a{s}b", "x{}", "x{,", "a{1,b}",
                                         r"\{e}", "[{]e}", "[]{e}]", r"\N{DIGIT ONE}{e}", "(?x)a {e} # (", "a{2}{e}"])
def test_braces_are_not_fuzzy_matching(expression):
    """`foo{e}` is plain text in ``re`` and "foo with any mistakes" in ``regex``."""
    old, new = re.compile(expression), Pattern(expression)
    texts = ["my-job", "m-job", "my{d}-job", "foo", "fo", "fxo", "foo{e}", "foo{e<=1}", "foo{i}", "", "a{s}b", "axb", "ab",
             "x{}", "x", "x{,", "a{1,b}", "{e}", "e}", "1{e}", "1", "a{e}", "a", "aa", "aa{e}"]
    assert [new.search(t) for t in texts] == [bool(old.search(t)) for t in texts]


@pytest.mark.skipif(not pathlib.Path("/proc/self/status").exists(), reason="reads Linux's /proc")
def test_many_different_patterns_leave_no_memory_behind():
    """``regex`` keeps the last 500 patterns: 60 big ones took a server from 70 to 900 MB."""
    script = """
import pathlib, re
from mcp_jenkins_client.patterns import Pattern
held = lambda: int(re.search(r"VmRSS:\\s+(\\d+)", pathlib.Path("/proc/self/status").read_text())[1]) / 1024
before = held()
for number in range(300):
    assert Pattern(f"[a-z]{{4900}}x{number}").search("x") is False
print(held() - before)
"""
    grown = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert float(grown.stdout) < 20


def test_known_differences_from_re():
    """``regex`` follows Unicode here, ``re`` its own older rules. Kept in view, not worked around."""
    assert (bool(re.search(r"\w", "²")), Pattern(r"\w").search("²")) == (True, False)
    assert (bool(re.search(r"\s", "\x1c")), Pattern(r"\s").search("\x1c")) == (True, False)


def test_search_jobs_runaway_pattern(mock_client, monkeypatch):
    monkeypatch.setattr(patterns, "MATCH_SECONDS", 0.2)
    mock_client.get_all_jobs.return_value = [{"name": VICTIM}]
    with pytest.raises(PatternTooExpensive):
        search_jobs(RUNAWAY)
