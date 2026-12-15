# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import os

import pytest

from mcp_jenkins_client.config import ServerSettings, Settings


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.setenv("JENKINS_USERNAME", "admin")
    monkeypatch.setenv("JENKINS_API_TOKEN", "secret123")
    settings = Settings()
    assert settings.jenkins_url == "http://jenkins.example.com"
    assert settings.jenkins_username == "admin"
    assert settings.jenkins_api_token == "secret123"


def test_settings_missing_url_raises(monkeypatch):
    monkeypatch.delenv("JENKINS_URL", raising=False)
    monkeypatch.delenv("JENKINS_USERNAME", raising=False)
    monkeypatch.delenv("JENKINS_API_TOKEN", raising=False)
    try:
        Settings()
        assert False, "Should have raised"
    except Exception:
        pass


def test_settings_error_hides_the_token(monkeypatch):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.delenv("JENKINS_USERNAME", raising=False)
    monkeypatch.setenv("JENKINS_API_TOKEN", "sekret")
    with pytest.raises(ValueError) as error:
        Settings()
    assert "jenkins_username" in str(error.value)
    assert "sekret" not in str(error.value) + repr(error.value)


def test_server_settings_need_no_credentials(monkeypatch):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.delenv("JENKINS_USERNAME", raising=False)
    monkeypatch.delenv("JENKINS_API_TOKEN", raising=False)
    settings = ServerSettings()
    assert (settings.mcp_transport, settings.mcp_host, settings.mcp_port) == ("stdio", "127.0.0.1", 8000)
    assert not hasattr(settings, "jenkins_api_token")
