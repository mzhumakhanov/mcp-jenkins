# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.views import (
    list_views, get_view_config, create_view,
    reconfig_view, delete_view, view_exists,
)


def test_list_views(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "views": [
            {"name": "All", "url": "http://j/view/All/"},
            {"name": "My View", "url": "http://j/view/My%20View/"},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response
    result = json.loads(list_views())
    assert len(result["items"]) == 2
    assert result["items"][0]["name"] == "All"


def test_get_view_config(mock_client):
    mock_client.get_view_config.return_value = '<listView><name>My View</name></listView>'
    result = get_view_config(view_name="My View")
    assert "<listView>" in result
    mock_client.get_view_config.assert_called_once_with("My View")


def test_create_view(mock_client):
    config = '<listView><name>New View</name></listView>'
    result = json.loads(create_view(view_name="New View", config_xml=config))
    assert result["result"] is True
    mock_client.create_view.assert_called_once_with("New View", config)


def test_reconfig_view(mock_client):
    config = '<listView><name>My View</name><description>Updated</description></listView>'
    result = json.loads(reconfig_view(view_name="My View", config_xml=config))
    assert result["result"] is True
    mock_client.reconfig_view.assert_called_once_with("My View", config)


def test_delete_view(mock_client):
    result = json.loads(delete_view(view_name="My View"))
    assert result["result"] is True
    mock_client.delete_view.assert_called_once_with("My View")


def test_view_exists_true(mock_client):
    mock_client.view_exists.return_value = True
    result = json.loads(view_exists(view_name="My View"))
    assert result["exists"] is True


def test_view_exists_false(mock_client):
    mock_client.view_exists.return_value = False
    result = json.loads(view_exists(view_name="Nope"))
    assert result["exists"] is False
