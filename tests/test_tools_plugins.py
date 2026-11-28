# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.plugins import list_plugins, get_plugin_info


def test_list_plugins(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "plugins": [
            {"shortName": "git", "version": "5.0.0", "active": True},
            {"shortName": "pipeline", "version": "2.6", "active": True},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response
    result = json.loads(list_plugins())
    assert len(result["items"]) == 2
    assert result["items"][0]["shortName"] == "git"


def test_list_plugins_pagination(mock_client):
    mock_response = MagicMock()
    plugins = [{"shortName": f"plugin{i}"} for i in range(10)]
    mock_response.text = json.dumps({"plugins": plugins})
    mock_client.jenkins_request.return_value = mock_response
    result = json.loads(list_plugins(offset=0, limit=10))
    assert result["has_more"] is True


def test_get_plugin_info(mock_client):
    mock_client.get_plugin_info.return_value = {"shortName": "git", "longName": "Git plugin", "version": "5.0.0", "active": True, "enabled": True}
    result = json.loads(get_plugin_info(plugin_name="git"))
    assert result["shortName"] == "git"
    assert result["version"] == "5.0.0"
    mock_client.get_plugin_info.assert_called_once_with("git")
