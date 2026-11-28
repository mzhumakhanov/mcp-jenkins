# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
from unittest.mock import MagicMock

import pytest
from mcp_jenkins_client.tools.system import (
    get_server_info,
    get_whoami,
    get_version,
    quiet_down,
    run_groovy_script,
    check_jenkinsfile_syntax,
)


def test_get_server_info(mock_client):
    mock_client.get_info.return_value = {"mode": "NORMAL", "nodeDescription": "master"}
    result = json.loads(get_server_info())
    assert result["mode"] == "NORMAL"
    mock_client.get_info.assert_called_once()


def test_get_whoami(mock_client):
    mock_client.get_whoami.return_value = {"fullName": "admin", "id": "admin"}
    result = json.loads(get_whoami())
    assert result["fullName"] == "admin"
    mock_client.get_whoami.assert_called_once()


def _response_with_headers(headers: dict):
    resp = MagicMock()
    resp.headers = headers
    return resp


def test_get_version(mock_client):
    mock_client.jenkins_request.return_value = _response_with_headers({"X-Jenkins": "2.450"})
    assert get_version() == "2.450"


def test_get_version_explains_a_missing_header(mock_client):
    """python-jenkins raised a bare KeyError('x-jenkins') when a reverse proxy strips the header."""
    mock_client.jenkins_request.return_value = _response_with_headers({"Server": "nginx"})
    with pytest.raises(RuntimeError, match="X-Jenkins"):
        get_version()


def test_quiet_down(mock_client):
    result = json.loads(quiet_down())
    assert result["result"] is True
    mock_client.quiet_down.assert_called_once()


def test_run_groovy_script(mock_client):
    mock_client.run_script.return_value = "hello world"
    result = run_groovy_script(script='println "hello world"')
    assert result == "hello world"
    mock_client.run_script.assert_called_once_with('println "hello world"', node=None)


def test_run_groovy_script_on_node(mock_client):
    mock_client.run_script.return_value = "result"
    result = run_groovy_script(script="script", node="agent1")
    mock_client.run_script.assert_called_once_with("script", node="agent1")
    assert result == "result"


def test_check_jenkinsfile_syntax(mock_client):
    mock_client.check_jenkinsfile_syntax.return_value = "Jenkinsfile successfully validated."
    result = check_jenkinsfile_syntax(jenkinsfile='pipeline { agent any; stages { stage("Build") { steps { echo "hi" } } } }')
    assert "successfully" in result
    mock_client.check_jenkinsfile_syntax.assert_called_once()
