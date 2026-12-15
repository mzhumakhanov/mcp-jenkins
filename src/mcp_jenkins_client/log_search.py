# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Pattern search over a build's log text, read through the log store."""

from collections import deque

from mcp_jenkins_client.log_lines import iter_lines
from mcp_jenkins_client.log_text import log_chunks
from mcp_jenkins_client.patterns import Pattern
from mcp_jenkins_client.server import check_cancelled, report_progress

# A result larger than the MCP client accepts is dropped whole, so lines and the
# whole result are bounded. One 400 KB line (a base64 blob) is enough to need it.
MAX_LINE_CHARS = 2_000
SEARCH_CHAR_BUDGET = 200_000
# How often the search tells the client it is still scanning.
PROGRESS_EVERY_LINES = 100_000
CANCEL_EVERY_LINES = 200  # how often it looks whether the client still wants it

_METACHARS = b".^$*+?{}[]\\()"


def literal_words(pattern: str) -> list[bytes] | None:
    """The pattern's ``|`` alternatives as bytes when all are plain ASCII words, else None.

    Spaces, colons and dashes are fine (``exit code 1``); regex metacharacters and
    non-ASCII are not. The caller lowercases the words when matching ignores case.
    """
    if not pattern.isascii():
        return None
    raw = pattern.encode("ascii")
    if raw.translate(None, _METACHARS) != raw:
        return None
    words = raw.split(b"|")
    return words if all(words) else None


def search(
    job_name: str,
    build_number: int,
    pattern: str,
    *,
    context_lines: int,
    max_matches: int,
    ignore_case: bool,
    from_offset: int,
    count_all: bool,
    timestamp: int | None = None,
) -> dict:
    """Matches of ``pattern`` in lines starting at or after ``from_offset``.

    Plain-word patterns (``literal_words``) match by substring search, others by a
    ``Pattern`` per line; both give identical results.
    The log is always read from 0, so line numbers are absolute and context before
    ``from_offset`` is there. Stops once ``max_matches`` matches and their context are
    collected, unless ``count_all``. ``next_offset`` is where the next page starts: the
    line after the last returned match, else the end of the text, or on a running build
    the start of its unfinished last line.
    """
    regex = Pattern(pattern, ignore_case)  # before any request
    words = literal_words(pattern)
    if words is None:
        hit = regex.search
    else:
        if ignore_case:
            words = [w.lower() for w in words]

        def hit(text):
            # bytes.lower() folds only ASCII; re.IGNORECASE also folds e.g. ſ and K.
            if ignore_case and not text.isascii():
                return regex.search(text)
            hay = text.encode("utf-8")
            if ignore_case:
                hay = hay.lower()
            for w in words:
                if w in hay:
                    return True
            return False

    context_lines = max(0, min(int(context_lines), 20))
    max_matches = max(1, min(int(max_matches), 200))
    from_offset = max(0, int(from_offset))

    before: deque = deque(maxlen=context_lines)
    matches: list[dict] = []
    pending: list[dict] = []  # matches still collecting their after context
    total = used = lines = 0
    next_offset = None  # start of the line after the last returned match, once read
    last = None  # offset of the last line read
    tail = b"\n"  # last byte of the text
    scanned_all = True
    with log_chunks(job_name, build_number, 0, timestamp) as reader:

        def chunks():
            nonlocal tail
            for chunk in reader:
                tail = chunk[-1:] or tail
                yield chunk

        for number, offset, text in iter_lines(chunks()):
            if matches and next_offset is None:
                next_offset = offset
            full = len(matches) >= max_matches or used >= SEARCH_CHAR_BUDGET
            if full and not pending and not count_all:
                scanned_all = False
                break
            lines, last = number, offset
            if number % CANCEL_EVERY_LINES == 0:
                check_cancelled()
            if number % PROGRESS_EVERY_LINES == 0:
                report_progress(offset, None, f"scanned {number:,} lines, {total} matches")
            clipped = text[:MAX_LINE_CHARS]
            for entry in pending:
                entry["after"].append(clipped)
                used += len(clipped)
            pending = [entry for entry in pending if len(entry["after"]) < context_lines]
            if offset >= from_offset and hit(text):
                total += 1
                if not full:
                    entry = {"line_number": number, "byte_offset": offset, "line": clipped,
                             "before": list(before), "after": []}
                    used += len(clipped) + sum(map(len, entry["before"]))
                    matches.append(entry)
                    next_offset = None
                    if context_lines:
                        pending.append(entry)
            before.append(clipped)
        length, finished = reader.length, reader.finished
    if next_offset is None:
        # A running build's unfinished last line may still complete into a match. (For a
        # line over MAX_LINE_BYTES, `last` is its last piece: the earlier ones are final.)
        unfinished = not finished and tail != b"\n" and last is not None
        next_offset = last if unfinished else length
    return {
        "matches": matches,
        "returned": len(matches),
        "total_matches": total,
        "truncated": total > len(matches) or not scanned_all,
        "scanned_all": scanned_all,
        "next_offset": next_offset,
        "lines_scanned": lines,
        "pattern": pattern,
    }
