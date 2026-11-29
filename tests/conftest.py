# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import pytest
from unittest.mock import MagicMock


@pytest.fixture
def mock_client(monkeypatch):
    client = MagicMock()
    client.server = "http://jenkins.example.com"
    import mcp_jenkins_client.server as server_module
    monkeypatch.setattr(server_module, "_jenkins_client", client)
    return client


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.fixture
def fake(mock_client, monkeypatch):
    from fake_jenkins import FakeJenkins

    # The log store reads Settings(), which needs the three required variables.
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.setenv("JENKINS_USERNAME", "admin")
    monkeypatch.setenv("JENKINS_API_TOKEN", "secret123")
    fake = FakeJenkins()
    fake.install(mock_client)
    return fake
