# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Regex search over a build's log text, read through the log store."""

import re
from collections import deque

from mcp_jenkins_client.log_lines import iter_lines
from mcp_jenkins_client.log_text import log_chunks
from mcp_jenkins_client.server import report_progress

# A result larger than the MCP client accepts is dropped whole, so lines and the
# whole result are bounded. One 400 KB line (a base64 blob) is enough to need it.
MAX_LINE_CHARS = 2_000
SEARCH_CHAR_BUDGET = 200_000
# How often the search tells the client it is still scanning.
PROGRESS_EVERY_LINES = 100_000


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
    """Matches of ``pattern`` (``re.search`` per line) in lines starting at or after ``from_offset``.

    The log is always read from 0, so line numbers are absolute and context before
    ``from_offset`` is there. Stops once ``max_matches`` matches and their context are
    collected, unless ``count_all``. ``next_offset`` is where the next page starts.
    """
    regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)  # before any request
    context_lines = max(0, min(int(context_lines), 20))
    max_matches = max(1, min(int(max_matches), 200))
    from_offset = max(0, int(from_offset))

    before: deque = deque(maxlen=context_lines)
    matches: list[dict] = []
    pending: list[dict] = []  # matches still collecting their after context
    total = used = lines = 0
    next_offset = None  # start of the line after the last returned match, once read
    scanned_all = True
    with log_chunks(job_name, build_number, 0, timestamp) as reader:
        for number, offset, text in iter_lines(reader):
            if matches and next_offset is None:
                next_offset = offset
            full = len(matches) >= max_matches or used >= SEARCH_CHAR_BUDGET
            if full and not pending and not count_all:
                scanned_all = False
                break
            lines = number
            if number % PROGRESS_EVERY_LINES == 0:
                report_progress(offset, None, f"scanned {number:,} lines, {total} matches")
            clipped = text[:MAX_LINE_CHARS]
            for entry in pending:
                entry["after"].append(clipped)
                used += len(clipped)
            pending = [entry for entry in pending if len(entry["after"]) < context_lines]
            if offset >= from_offset and regex.search(text):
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
        length = reader.length
    return {
        "matches": matches,
        "returned": len(matches),
        "total_matches": total,
        "truncated": total > len(matches),
        "scanned_all": scanned_all,
        "next_offset": length if next_offset is None else next_offset,
        "lines_scanned": lines,
        "pattern": pattern,
    }
