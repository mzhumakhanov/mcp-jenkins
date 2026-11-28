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


def iter_console_lines(job_name: str, build_number: int, chunk_size: int = 1 << 20):
    """Stream the console log, yielding ``(line_number, byte_offset, line)``.

    Splits on raw bytes so ``byte_offset`` stays exact for CRLF logs (Windows
    agents emit them), and never holds the whole log in memory.

    A run longer than ``MAX_LINE_BYTES`` without a newline is emitted as several
    pieces rather than buffered whole — conan/pip progress output advances with
    bare ``\\r`` and can run for megabytes before the next ``\\n``. Byte offsets
    stay exact across the split; line numbers count the pieces.
    """
    client = get_jenkins_client()
    url = build_url(job_name, build_number, "logText/progressiveText")
    req = requests.Request("GET", url, params={"start": 0})
    response = client.jenkins_request(req, stream=True)

    buf = b""
    offset = 0
    lineno = 0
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
                    yield lineno, offset, raw.decode("utf-8", "replace")
                    offset += MAX_LINE_BYTES
                    continue
                break
            raw, buf = buf[:i], buf[i + 1:]
            lineno += 1
            yield lineno, offset, raw.rstrip(b"\r").decode("utf-8", "replace")
            offset += i + 1
    if buf:
        lineno += 1
        yield lineno, offset, buf.rstrip(b"\r").decode("utf-8", "replace")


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
