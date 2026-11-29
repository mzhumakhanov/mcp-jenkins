# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""Linear-time splitting of a console log byte stream into lines."""

from collections.abc import Iterable, Iterator

MAX_LINE_BYTES = 64 * 1024


def utf8_boundary(data: bytes, end: int) -> int:
    """Move ``end`` back so it does not split a UTF-8 character (forward if that empties it)."""
    if end >= len(data):
        return len(data)
    start = end
    while start > 0 and end - start < 3 and (data[start] & 0xC0) == 0x80:
        start -= 1  # back over continuation bytes to the lead byte
    lead = data[start]
    length = 4 if lead >= 0xF0 else 3 if lead >= 0xE0 else 2 if lead >= 0xC0 else 1
    if start + length <= end:
        return end  # the character before end is complete
    return start if start > 0 else min(len(data), start + length)


def _cuts(buf, base, number, ls, ps, k, end):
    """Yield the pieces of the line at buf[ls:end] that are cut at multiples of MAX_LINE_BYTES.

    Returns the start of the piece still open and the index of the next cut.
    """
    while end - ls > k * MAX_LINE_BYTES:
        cut = utf8_boundary(buf, ls + k * MAX_LINE_BYTES)
        yield number, base + ps, buf[ps:cut].decode("utf-8", "replace")
        ps, k = cut, k + 1
    return ps, k


def iter_lines(
    chunks: Iterable[bytes], start_offset: int = 0, first_line: int = 1
) -> Iterator[tuple[int, int, str]]:
    """Yield ``(line_number, offset, text)`` for each line of the stream.

    ``offset`` counts bytes from ``start_offset``. ``text`` has no terminator
    (``\\n`` or ``\\r\\n``). A line longer than ``MAX_LINE_BYTES`` comes out in
    pieces cut at fixed multiples from its start, each cut moved back to a
    character boundary; the pieces share the line number.
    """
    buf = b""
    base, number = start_offset, first_line  # base: offset of buf[0]
    ls = ps = scan = 0  # line start, open piece start, next byte to search
    k = 1  # index of the next cut in the current line
    for chunk in chunks:
        buf += chunk
        while True:
            nl = buf.find(b"\n", scan)
            if nl >= 0:
                end = nl - (nl > ps and buf[nl - 1] == 13)
            else:
                # no terminator yet: the last byte may be the \r of a CRLF
                end = len(buf) - 1
            ps, k = yield from _cuts(buf, base, number, ls, ps, k, end)
            if nl < 0:
                break
            yield number, base + ps, buf[ps:end].decode("utf-8", "replace")
            number += 1
            ls = ps = scan = nl + 1
            k = 1
        scan = len(buf)
        base, buf, ls, scan, ps = base + ps, buf[ps:], ls - ps, scan - ps, 0
    if ps < len(buf):  # last line without a newline
        end = len(buf) - (buf[-1] == 13)
        ps, k = yield from _cuts(buf, base, number, ls, ps, k, end)
        yield number, base + ps, buf[ps:end].decode("utf-8", "replace")
