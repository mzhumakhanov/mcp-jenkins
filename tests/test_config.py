# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import os
from mcp_jenkins_client.config import Settings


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
