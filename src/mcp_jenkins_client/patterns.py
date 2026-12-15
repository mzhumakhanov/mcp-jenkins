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
MAX_SIZE = 100_000  # see _size; ten times more took 0.6 s to compile, a hundred times 2.7 GB


class PatternTooExpensive(ValueError):
    def __init__(self, why: str):
        super().__init__(f"pattern is too expensive: {why}; use plain words or a simpler pattern")


class Budget:
    """The computing time one tool call may spend with its patterns.

    Counted from the first search, in the one thread that runs the call. Waiting for a
    download or for other calls is free.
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

# What matters for _size: escapes and classes (skipped whole), groups, counts.
_TOKENS = re.compile(r"\\.|\[\^?\]?(?:\\.|[^\]\\])*\]|[()]|\{(\d*),?(\d*)\}", re.DOTALL)


def _size(expression: str) -> int:
    """About how many items ``regex`` makes of it: it writes out counted repeats, nested
    ones multiplied, where ``re`` keeps the count. For an expression ``re`` accepts."""
    sizes, group, group_end = [len(expression)], 0, -1
    for token in _TOKENS.finditer(expression):
        if token[0] == "(":
            sizes.append(1)
        elif token[0] == ")":
            group, group_end = sizes.pop(), token.end()
            sizes[-1] += group
        elif token[0][0] == "{" and (count := token[2] or token[1]):
            sizes[-1] += int(count) * (group if token.start() == group_end else 1)
    return max(sizes)


class Pattern:
    def __init__(self, expression: str, ignore_case: bool = False):
        re.compile(expression)  # what ``re`` refuses stays refused, with its error
        if _size(expression) > MAX_SIZE:
            raise PatternTooExpensive("it is too big, or its counts multiply to too much")
        self._compiled = regex.compile(expression, regex.IGNORECASE if ignore_case else 0)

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
