# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.nodes import (
    list_nodes, get_node_info, get_node_config,
    delete_node, enable_node, disable_node,
)


def test_list_nodes(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "computer": [
            {"displayName": "Built-In Node", "offline": False},
            {"displayName": "agent1", "offline": True},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response
    result = json.loads(list_nodes())
    assert len(result["items"]) == 2
    assert result["items"][0]["displayName"] == "Built-In Node"


def test_get_node_info(mock_client):
    mock_client.get_node_info.return_value = {"displayName": "agent1", "offline": False, "numExecutors": 4}
    result = json.loads(get_node_info(node_name="agent1"))
    assert result["displayName"] == "agent1"
    mock_client.get_node_info.assert_called_once_with("agent1")


def test_get_node_config(mock_client):
    mock_client.get_node_config.return_value = "<slave><name>agent1</name></slave>"
    result = get_node_config(node_name="agent1")
    assert "<slave>" in result
    mock_client.get_node_config.assert_called_once_with("agent1")


def test_delete_node(mock_client):
    result = json.loads(delete_node(node_name="agent1"))
    assert result["result"] is True
    mock_client.delete_node.assert_called_once_with("agent1")


def test_enable_node(mock_client):
    result = json.loads(enable_node(node_name="agent1"))
    assert result["result"] is True
    mock_client.enable_node.assert_called_once_with("agent1")


def test_disable_node(mock_client):
    result = json.loads(disable_node(node_name="agent1"))
    assert result["result"] is True
    mock_client.disable_node.assert_called_once_with("agent1", msg="")


def test_disable_node_with_message(mock_client):
    result = json.loads(disable_node(node_name="agent1", message="maintenance"))
    assert result["result"] is True
    mock_client.disable_node.assert_called_once_with("agent1", msg="maintenance")
