# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
from urllib.parse import quote

import requests

from mcp_jenkins_client.server import get_jenkins_client


def build_job_url_path(name: str) -> str:
    parts = name.strip("/").split("/")
    return "/".join(f"job/{quote(p, safe='')}" for p in parts)


def job_url(job_name: str, suffix: str = "") -> str:
    """Absolute URL for a job sub-resource.

    Mirrors python-jenkins' own encoding (``_get_job_folder`` +
    ``_get_encoded_params``) so multibranch job names containing ``/`` — which
    arrive already percent-encoded as ``%2F`` — become ``%252F`` in the URL.
    """
    client = get_jenkins_client()
    folder_url, short_name = client._get_job_folder(job_name)
    base = (
        f"{client.server.rstrip('/')}/"
        f"{quote(folder_url.encode('utf8'))}"
        f"job/{quote(short_name.encode('utf8'))}"
    )
    return f"{base}/{suffix.lstrip('/')}" if suffix else base


def build_url(job_name: str, build_number: int, suffix: str = "") -> str:
    """Absolute URL for a build sub-resource."""
    base = f"{job_url(job_name)}/{build_number}"
    return f"{base}/{suffix.lstrip('/')}" if suffix else base


def _header_int(response, name: str, default: int) -> int:
    try:
        return int(str(response.headers.get(name)))
    except (TypeError, ValueError, AttributeError):
        return default


def fetch_console_chunk(job_name: str, build_number: int, start: int = 0):
    """Fetch console output from byte ``start`` via the progressive log API.

    Uses ``/logText/progressiveText?start=N``, which transfers only the
    requested tail rather than the whole log (``/consoleText`` does the latter,
    which made windowed reads re-download multi-hundred-MB logs on every call).

    Returns ``(data: bytes, text_size: int, has_more: bool)`` where ``text_size``
    is the total bytes currently available for the build.
    """
    client = get_jenkins_client()
    url = build_url(job_name, build_number, "logText/progressiveText")
    req = requests.Request("GET", url, params={"start": max(0, int(start))})
    response = client.jenkins_request(req)
    data = response.content if isinstance(response.content, bytes) else b""
    text_size = _header_int(response, "X-Text-Size", max(0, int(start)) + len(data))
    has_more = str(response.headers.get("X-More-Data", "")).lower() == "true"
    return data, text_size, has_more


MAX_LINE_BYTES = 64 * 1024


def to_log_position(sent_offset: int, crlf_before: int, sent_total: int, raw_total: int) -> int:
    """Map a byte position in the text progressiveText sent to one in Jenkins' raw log.

    Jenkins sends every lone LF as CRLF, but ``start=`` and ``X-Text-Size`` count
    raw bytes, so ``sent_total - raw_total`` CRs were added. If that equals the
    number of CRLFs, all were added (Linux agents) and the result is exact; if 0,
    none were (Windows agents). When a log mixes both, an original CRLF and an
    added one look the same: assume as many added CRs as possible came first, so
    the result is at or before the true position, never past it — by at most
    ``log_position_slack()`` bytes.
    """
    added = max(0, sent_total - raw_total)
    return sent_offset - min(crlf_before, added)


def log_position_slack(crlf_before: int, sent_total: int, raw_total: int, crlf_total: int) -> int:
    """How many bytes before the true position ``to_log_position()`` may land.

    Bounded by the number of lines in the rarer line-ending style, so it is 0 for a
    log with one style and can reach thousands of bytes when, say, a Windows
    agent's CRLF output is followed by a Linux controller's ``[Pipeline]`` lines.
    """
    added = max(0, sent_total - raw_total)
    original = max(0, crlf_total - added)
    return min(crlf_before, added) - max(0, crlf_before - original)


def log_positions_exact(sent_total: int, raw_total: int, crlf_total: int) -> bool:
    added = sent_total - raw_total
    return added == 0 or added == crlf_total


def iter_console_lines(
    job_name: str, build_number: int, chunk_size: int = 1 << 20, stats: dict | None = None
):
    """Stream the console log, yielding ``(line_number, sent_offset, line, crlf_before)``.

    ``sent_offset`` is a position in the text as Jenkins sent it, and
    ``crlf_before`` counts CRLF line ends before it. Pass both to
    ``to_log_position()`` together with the totals this fills into ``stats`` once
    the stream ends (``sent_total``, ``raw_total``, ``crlf_total``) to get a
    position ``get_build_console_output`` can read from. ``stats`` is filled only
    when the generator is exhausted, so a caller that stops early has no totals
    and cannot convert positions. Splits on raw bytes and never holds the whole
    log in memory.

    A run longer than ``MAX_LINE_BYTES`` without a newline is emitted as several
    pieces rather than buffered whole — conan/pip progress output advances with
    bare ``\\r`` and can run for megabytes before the next ``\\n``. Byte offsets
    stay exact across the split; line numbers count the pieces.
    """
    client = get_jenkins_client()
    url = build_url(job_name, build_number, "logText/progressiveText")
    req = requests.Request("GET", url, params={"start": 0})
    response = client.jenkins_request(req, stream=True)
    raw_total = _header_int(response, "X-Text-Size", -1)

    buf = b""
    offset = 0
    lineno = 0
    crlf = 0
    for chunk in response.iter_content(chunk_size=chunk_size):
        if not chunk:
            continue
        buf += chunk
        while True:
            i = buf.find(b"\n")
            if i < 0:
                if len(buf) > MAX_LINE_BYTES:
                    raw, buf = buf[:MAX_LINE_BYTES], buf[MAX_LINE_BYTES:]
                    lineno += 1
                    yield lineno, offset, raw.decode("utf-8", "replace"), crlf
                    offset += MAX_LINE_BYTES
                    continue
                break
            raw, buf = buf[:i], buf[i + 1:]
            lineno += 1
            yield lineno, offset, raw.rstrip(b"\r").decode("utf-8", "replace"), crlf
            offset += i + 1
            if raw.endswith(b"\r"):
                crlf += 1
    if buf:
        lineno += 1
        yield lineno, offset, buf.rstrip(b"\r").decode("utf-8", "replace"), crlf
        offset += len(buf)
    if stats is not None:
        # No X-Text-Size header: nothing to compare against, so treat positions as raw.
        stats.update(sent_total=offset, raw_total=raw_total if raw_total >= 0 else offset,
                     crlf_total=crlf)


def paginated_request(
    path: str,
    list_field: str,
    tree_fields: str,
    offset: int = 0,
    limit: int = 50,
) -> dict:
    client = get_jenkins_client()
    base_url = client.server.rstrip("/")
    if path:
        url = f"{base_url}/{path}/api/json"
    else:
        url = f"{base_url}/api/json"

    tree = f"{list_field}[{tree_fields}]{{{offset},{offset + limit}}}"
    req = requests.Request("GET", url, params={"tree": tree})
    response = client.jenkins_request(req)
    data = json.loads(response.text)
    items = data.get(list_field, [])

    return {
        "items": items,
        "offset": offset,
        "limit": limit,
        "has_more": len(items) == limit,
    }
