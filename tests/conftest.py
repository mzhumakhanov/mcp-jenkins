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
