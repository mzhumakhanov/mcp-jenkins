# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

from unittest.mock import ANY, patch, MagicMock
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
            timeout=ANY,
        )
        assert client is mock_jenkins.return_value


def _client_timeout(monkeypatch, env_timeout=None):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.setenv("JENKINS_USERNAME", "admin")
    monkeypatch.setenv("JENKINS_API_TOKEN", "secret123")
    if env_timeout is None:
        monkeypatch.delenv("JENKINS_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("JENKINS_TIMEOUT", env_timeout)
    reset_client()
    with patch("mcp_jenkins_client.server.jenkins.Jenkins") as mock_jenkins:
        get_jenkins_client()
    reset_client()
    return mock_jenkins.call_args.kwargs.get("timeout")


def test_client_gets_finite_timeout_by_default(monkeypatch):
    """Without one, python-jenkins never times out: a stalled Jenkins hung a call for 3.5 h."""
    timeout = _client_timeout(monkeypatch)
    assert isinstance(timeout, (int, float))
    assert 0 < timeout <= 300


def test_client_timeout_comes_from_env(monkeypatch):
    assert _client_timeout(monkeypatch, env_timeout="5") == 5.0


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
