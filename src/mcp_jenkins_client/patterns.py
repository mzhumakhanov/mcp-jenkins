# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Regular expressions written by the caller, matched without risking the process.

Python's ``re`` holds the interpreter lock for a whole match, and a bad pattern
(``(a+)+$``) can need hours for one line: nothing else runs, no call can be cancelled.
``regex`` takes the same patterns and can end a match after a time, or run it without
the lock. The lock is given up only for a match that turns out slow: doing it for every
line makes two searches at once 20 times slower, as each then waits for the lock again.
"""

import re
import threading
import time
from collections.abc import Iterator
from contextvars import ContextVar

import regex

try:
    from re import _parser
except ImportError:  # Python 3.10
    import sre_parse as _parser

# Both limits per match are CPU time of the whole process, which is what ``regex``
# counts: with other work running a match ends sooner, after a second or two.
QUICK_SECONDS = 0.02  # holding the lock; nearly every match ends here
MATCH_SECONDS = 5.0  # then again without it
CALL_SECONDS = 60.0  # all matches of one tool call
PARALLEL = 4  # slow matches at once in this process
MAX_SIZE = 5_000  # see _size; a million took 0.6 s to compile, ten million 2.7 GB


class PatternTooExpensive(ValueError):
    def __init__(self, why: str):
        super().__init__(f"pattern is too expensive: {why}; use plain words or a simpler pattern")


class Budget:
    """The computing time one tool call may use from its first search on, matching and the
    work around it, in the one thread that runs it. Waiting for a download or for other
    calls is free.
    """

    def __init__(self, seconds: float = CALL_SECONDS):
        self._seconds, self._end, self._searches = seconds, None, 0

    def count_search(self) -> None:
        self._searches += 1
        if self._searches % 64 == 1:  # the clock costs as much as a short match
            self.check()

    def check(self) -> None:
        now = time.thread_time()
        if self._end is None:
            self._end = now + self._seconds
        elif now > self._end:
            raise PatternTooExpensive(f"it needs more than {self._seconds:g} s for this text")


# Set per tool call (``server.tool``); without one only the limits per match apply.
budget: ContextVar[Budget | None] = ContextVar("budget", default=None)

_slots = threading.BoundedSemaphore(PARALLEL)

# Everything in which a brace may not be touched (escapes, classes, counts), or a lone one.
_BRACES = re.compile(r"\\N\{[^}]*\}|\\.|\[\^?\]?(?:\\.|[^\]\\])*\]|\{\d*,?\d*\}|(\{)", re.DOTALL)


def _without_fuzzy_braces(expression: str) -> str:
    """``x{e}`` is plain text in ``re`` and "x with mistakes" in ``regex``."""
    return _BRACES.sub(lambda token: "\\{" if token[1] else token[0], expression)


def _size(parsed) -> int:
    """About how many items ``regex`` makes of it: it writes out counted repeats, nested
    ones multiplied, where ``re`` keeps the count. ``parsed`` is the tree ``re`` made, so
    no spelling (comments, spaces before a count) can hide a repeat."""
    total = 0
    for operation, argument in parsed:
        times = 1
        if str(operation) in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
            low, high, argument = argument
            times = max(1, low if high is _parser.MAXREPEAT else high)
        total += times * max(1, sum(map(_size, _subpatterns(argument))))
    return total


def _subpatterns(argument) -> Iterator:
    if isinstance(argument, _parser.SubPattern):
        yield argument
    elif isinstance(argument, (tuple, list)):
        for part in argument:
            yield from _subpatterns(part)


class Pattern:
    def __init__(self, expression: str, ignore_case: bool = False):
        # What ``re`` refuses stays refused, with its error.
        if len(expression) > MAX_SIZE or _size(_parser.parse(expression)) > MAX_SIZE:
            raise PatternTooExpensive("it is too big, or its counts multiply to too much")
        # Not kept: ``regex`` would hold on to the last 500 patterns of all users.
        self._compiled = regex.compile(_without_fuzzy_braces(expression), regex.IGNORECASE if ignore_case else 0,
                                       cache_pattern=False)

    def search(self, text: str) -> bool:
        """Whether the pattern matches somewhere in ``text``."""
        call = budget.get()
        if call is not None:
            call.count_search()
        try:
            return self._compiled.search(text, timeout=QUICK_SECONDS, concurrent=False) is not None
        except TimeoutError:
            pass
        if call is not None:
            call.check()
        with _slots:
            try:
                return self._compiled.search(text, timeout=MATCH_SECONDS, concurrent=True) is not None
            except TimeoutError:
                raise PatternTooExpensive(f"one match needs more than {MATCH_SECONDS:g} s") from None
