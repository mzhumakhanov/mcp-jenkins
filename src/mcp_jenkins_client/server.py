# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import jenkins
from mcp.server.fastmcp import FastMCP
from mcp_jenkins_client.config import Settings

mcp = FastMCP("mcp-jenkins-client")

_jenkins_client: jenkins.Jenkins | None = None


def get_jenkins_client() -> jenkins.Jenkins:
    global _jenkins_client
    if _jenkins_client is None:
        settings = Settings()
        _jenkins_client = jenkins.Jenkins(
            settings.jenkins_url,
            username=settings.jenkins_username,
            password=settings.jenkins_api_token,
        )
    return _jenkins_client


def reset_client() -> None:
    global _jenkins_client
    _jenkins_client = None


def main():
    import mcp_jenkins_client.tools  # noqa: F401
    mcp.run()
