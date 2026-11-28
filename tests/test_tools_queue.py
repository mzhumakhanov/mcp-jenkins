# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.queue import (
    get_queue_info,
    get_queue_item,
    wait_for_queue_item,
    cancel_queue_item,
)


def test_get_queue_info(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "items": [
            {"id": 100, "task": {"name": "job1"}, "why": "Waiting for executor"},
            {"id": 101, "task": {"name": "job2"}, "why": "In quiet period"},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response
    result = json.loads(get_queue_info())
    assert len(result["items"]) == 2
    assert result["items"][0]["id"] == 100


def test_get_queue_info_pagination(mock_client):
    mock_response = MagicMock()
    items = [{"id": i, "task": {"name": f"job{i}"}} for i in range(10)]
    mock_response.text = json.dumps({"items": items})
    mock_client.jenkins_request.return_value = mock_response
    result = json.loads(get_queue_info(offset=0, limit=10))
    assert result["has_more"] is True


def test_get_queue_item(mock_client):
    mock_client.get_queue_item.return_value = {"id": 100, "task": {"name": "my-job"}, "why": "Waiting", "blocked": True}
    result = json.loads(get_queue_item(queue_id=100))
    assert result["id"] == 100
    mock_client.get_queue_item.assert_called_once_with(100)


def test_wait_for_queue_item_resolves_build_number(mock_client):
    """build_job returns a queue_id; every build tool needs a build number."""
    mock_client.get_queue_item.side_effect = [
        {"id": 100, "why": "Waiting for next available executor"},
        {"id": 100, "executable": {"number": 25, "url": "http://j/job/x/25/"}},
    ]
    result = json.loads(wait_for_queue_item(queue_id=100, poll_interval_seconds=1))
    assert result["started"] is True
    assert result["build_number"] == 25
    assert result["build_url"] == "http://j/job/x/25/"
    assert result["polls"] == 2


def test_wait_for_queue_item_detects_cancellation(mock_client):
    mock_client.get_queue_item.return_value = {"id": 100, "cancelled": True}
    result = json.loads(wait_for_queue_item(queue_id=100))
    assert result["cancelled"] is True
    assert result["started"] is False


def test_wait_for_queue_item_times_out(mock_client):
    mock_client.get_queue_item.return_value = {"id": 100, "why": "Waiting for executor"}
    result = json.loads(wait_for_queue_item(queue_id=100, timeout_seconds=1))
    assert result["timed_out"] is True
    assert result["why"] == "Waiting for executor"


def test_cancel_queue_item(mock_client):
    result = json.loads(cancel_queue_item(queue_id=100))
    assert result["result"] is True
    mock_client.cancel_queue.assert_called_once_with(100)
