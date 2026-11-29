# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import jenkins
import pytest

from mcp_jenkins_client.build_ref import ALIASES, resolve_build_number
from mcp_jenkins_client.tools.builds import (
    get_build_env_vars,
    get_build_status,
    get_build_stages,
    get_build_test_report,
    search_build_console,
)


def json_response(payload: dict):
    resp = MagicMock()
    resp.text = json.dumps(payload)
    return resp


@pytest.mark.parametrize("alias", ALIASES)
def test_alias_resolves_with_one_tree_scoped_request(mock_client, alias):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response({"number": 7, "timestamp": 123})
    assert resolve_build_number("my-job", alias) == (7, 123)
    assert mock_client.jenkins_request.call_count == 1
    req = mock_client.jenkins_request.call_args[0][0]
    assert req.url.endswith(f"/job/my-job/{alias}/api/json")
    assert req.params == {"tree": "number,timestamp"}


def test_digits_resolve_without_a_request(mock_client):
    assert resolve_build_number("my-job", "42") == (42, None)
    assert resolve_build_number("my-job", 42) == (42, None)
    mock_client.jenkins_request.assert_not_called()


def test_unknown_string_lists_digits_and_the_aliases(mock_client):
    with pytest.raises(ValueError) as exc:
        resolve_build_number("my-job", "latest")
    assert "digits" in str(exc.value)
    for alias in ALIASES:
        assert alias in str(exc.value)


def test_missing_alias_build_is_a_value_error(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = jenkins.NotFoundException("404")
    with pytest.raises(ValueError, match="my-job has no lastSuccessfulBuild"):
        resolve_build_number("my-job", "lastSuccessfulBuild")


def test_get_build_status_with_alias_reports_the_resolved_number(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = [
        json_response({"number": 7, "timestamp": 123}),
        json_response({"number": 7, "result": "SUCCESS", "building": False}),
    ]
    result = json.loads(get_build_status(job_name="my-job", build_number="lastBuild"))
    assert result["build_number"] == 7
    assert "/7/api/json" in mock_client.jenkins_request.call_args[0][0].url


def test_get_build_status_with_a_number_adds_nothing(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response(
        {"number": 42, "result": "SUCCESS", "building": False}
    )
    result = json.loads(get_build_status(job_name="my-job", build_number=42))
    assert "build_number" not in result
    assert mock_client.jenkins_request.call_count == 1


@pytest.mark.parametrize("tool, method", [
    (get_build_env_vars, "get_build_env_vars"),
    (get_build_test_report, "get_build_test_report"),
    (get_build_stages, "get_build_stages"),
])
def test_alias_with_a_none_response_passes_through(mock_client, tool, method):
    """python-jenkins returns None for workflow env vars, a missing test report
    and non-pipeline stages; an alias must not turn that into a crash."""
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response({"number": 7, "timestamp": 123})
    getattr(mock_client, method).return_value = None
    assert tool(job_name="my-job", build_number="lastBuild") == "null"


def test_search_with_an_alias_skips_the_stores_key_request(fake, mock_client):
    fake.raw = b"ERROR: one\nok\n"
    fake.number = 7
    result = json.loads(
        search_build_console(job_name="my-job", build_number="lastBuild", pattern="error")
    )
    assert result["build_number"] == 7
    assert result["total_matches"] == 1
    paths = [urlsplit(c[0][0].url).path for c in mock_client.jenkins_request.call_args_list]
    assert paths == ["/job/my-job/lastBuild/api/json", "/job/my-job/7/logText/progressiveText"]
