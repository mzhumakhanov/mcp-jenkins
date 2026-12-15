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
from contextvars import ContextVar

import regex

# Both limits per match are CPU time of the whole process, which is what ``regex``
# counts: with other work running a match ends sooner, after a second or two.
QUICK_SECONDS = 0.02  # holding the lock; nearly every match ends here
MATCH_SECONDS = 5.0  # then again without it
CALL_SECONDS = 60.0  # all matches of one tool call
PARALLEL = 4  # slow matches at once in this process


class PatternTooExpensive(ValueError):
    def __init__(self, seconds: float):
        super().__init__(f"pattern is too expensive: it needs more than {seconds:g} s; "
                         "use plain words or a simpler pattern")


class Budget:
    """What is left of one call's matching time."""

    def __init__(self, seconds: float = CALL_SECONDS):
        self.seconds = self.left = seconds


# Set per tool call (``server.tool``); without one only the limit per match applies.
budget: ContextVar[Budget | None] = ContextVar("budget", default=None)

_slots = threading.BoundedSemaphore(PARALLEL)


class Pattern:
    def __init__(self, expression: str, ignore_case: bool = False):
        try:
            self._compiled = regex.compile(expression, regex.IGNORECASE if ignore_case else 0)
        except regex.error as exc:
            raise re.error(exc.msg, expression, exc.pos) from exc

    def search(self, text: str) -> bool:
        """Whether the pattern matches somewhere in ``text``."""
        call, started = budget.get(), time.perf_counter()
        if call is not None and call.left <= 0:
            raise PatternTooExpensive(call.seconds)
        try:
            try:
                return self._compiled.search(text, timeout=QUICK_SECONDS, concurrent=False) is not None
            except TimeoutError:
                return self._search_slowly(text)
        finally:
            if call is not None:
                call.left -= time.perf_counter() - started

    def _search_slowly(self, text: str) -> bool:
        with _slots:
            try:
                return self._compiled.search(text, timeout=MATCH_SECONDS, concurrent=True) is not None
            except TimeoutError:
                raise PatternTooExpensive(MATCH_SECONDS) from None
