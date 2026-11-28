# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

from unittest.mock import patch, MagicMock
from mcp_jenkins_client.server import get_jenkins_client, mcp, reset_client


def test_get_jenkins_client_creates_client(monkeypatch):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.setenv("JENKINS_USERNAME", "admin")
    monkeypatch.setenv("JENKINS_API_TOKEN", "secret123")
    reset_client()
    with patch("mcp_jenkins_client.server.jenkins.Jenkins") as mock_jenkins:
        mock_jenkins.return_value = MagicMock()
        client = get_jenkins_client()
        mock_jenkins.assert_called_once_with(
            "http://jenkins.example.com",
            username="admin",
            password="secret123",
        )
        assert client is mock_jenkins.return_value


def test_get_jenkins_client_caches(monkeypatch):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.setenv("JENKINS_USERNAME", "admin")
    monkeypatch.setenv("JENKINS_API_TOKEN", "secret123")
    reset_client()
    with patch("mcp_jenkins_client.server.jenkins.Jenkins") as mock_jenkins:
        mock_jenkins.return_value = MagicMock()
        client1 = get_jenkins_client()
        client2 = get_jenkins_client()
        assert client1 is client2
        mock_jenkins.assert_called_once()


def test_mcp_instance_exists():
    assert mcp is not None
    assert mcp.name == "mcp-jenkins-client"
