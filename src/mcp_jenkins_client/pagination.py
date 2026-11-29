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
