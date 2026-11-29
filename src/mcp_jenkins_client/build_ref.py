# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json

import jenkins
import requests

from mcp_jenkins_client.pagination import job_url
from mcp_jenkins_client.server import get_jenkins_client

ALIASES = ("lastBuild", "lastSuccessfulBuild", "lastFailedBuild", "lastCompletedBuild")


def resolve_build_number(job_name: str, build_number: int | str) -> tuple[int, int | None]:
    """``(number, timestamp)`` for a build reference.

    Digits pass through without a request. An alias costs one request and returns
    its timestamp too, so the log store can skip its own key request; a non-None
    timestamp therefore also marks that an alias was used.
    """
    if isinstance(build_number, int):
        return build_number, None
    text = str(build_number)
    if text.isdigit():
        return int(text), None
    if text in ALIASES:
        req = requests.Request(
            "GET", job_url(job_name, f"{text}/api/json"),
            params={"tree": "number,timestamp"},
        )
        try:
            data = json.loads(get_jenkins_client().jenkins_request(req).text)
        except jenkins.NotFoundException:
            raise ValueError(f"{job_name} has no {text}") from None
        return data["number"], data["timestamp"]
    raise ValueError(
        f"build_number must be digits or one of {', '.join(ALIASES)}; got {build_number!r}"
    )


def with_build_number(result: dict | None, build_number: int, timestamp: int | None) -> dict | None:
    """Stamp the resolved number onto a JSON-object response when an alias was used.

    A None response (workflow env vars, a missing test report, non-pipeline stages)
    is not a JSON object and passes through unchanged.
    """
    if timestamp is not None and isinstance(result, dict):
        result.setdefault("build_number", build_number)
    return result
