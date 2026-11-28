# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json

from mcp_jenkins_client.server import mcp, get_jenkins_client


@mcp.tool()
def get_server_info() -> str:
    """Get Jenkins server information including mode, description, and job counts."""
    client = get_jenkins_client()
    return json.dumps(client.get_info())


@mcp.tool()
def get_whoami() -> str:
    """Get information about the currently authenticated Jenkins user."""
    client = get_jenkins_client()
    return json.dumps(client.get_whoami())


@mcp.tool()
def get_version() -> str:
    """Get the Jenkins server version string."""
    client = get_jenkins_client()
    return client.get_version()


@mcp.tool()
def quiet_down() -> str:
    """Put Jenkins into quiet mode, preventing new builds from starting. Used to prepare for shutdown."""
    client = get_jenkins_client()
    client.quiet_down()
    return json.dumps({"result": True})


@mcp.tool()
def run_groovy_script(script: str, node: str | None = None) -> str:
    """Execute a Groovy script on the Jenkins server or a specific node. Returns the script output."""
    client = get_jenkins_client()
    return client.run_script(script, node=node)


@mcp.tool()
def check_jenkinsfile_syntax(jenkinsfile: str) -> str:
    """Validate a Jenkinsfile pipeline script for syntax errors."""
    client = get_jenkins_client()
    return client.check_jenkinsfile_syntax(jenkinsfile)
