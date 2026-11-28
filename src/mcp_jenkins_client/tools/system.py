# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json

import requests

from mcp_jenkins_client.server import tool, get_jenkins_client


@tool()
def get_server_info() -> str:
    """Get Jenkins server information including mode, description, and job counts."""
    client = get_jenkins_client()
    return json.dumps(client.get_info())


@tool()
def get_whoami() -> str:
    """Get information about the currently authenticated Jenkins user."""
    client = get_jenkins_client()
    return json.dumps(client.get_whoami())


@tool()
def get_version() -> str:
    """Get the Jenkins server version string."""
    # Not client.get_version(): it skips auth on the first call and raises a bare
    # KeyError when a reverse proxy strips the header.
    client = get_jenkins_client()
    response = client.jenkins_request(
        requests.Request("GET", f"{client.server.rstrip('/')}/api/json", params={"tree": "mode"})
    )
    version = response.headers.get("X-Jenkins")
    if not version:
        raise RuntimeError(
            "Jenkins sent no X-Jenkins header, so its version is unknown "
            "(a reverse proxy in front of Jenkins may strip it)"
        )
    return version


@tool()
def quiet_down() -> str:
    """Put Jenkins into quiet mode, preventing new builds from starting. Used to prepare for shutdown."""
    client = get_jenkins_client()
    client.quiet_down()
    return json.dumps({"result": True})


@tool()
def run_groovy_script(script: str, node: str | None = None) -> str:
    """Execute a Groovy script on the Jenkins server or a specific node. Returns the script output."""
    client = get_jenkins_client()
    return client.run_script(script, node=node)


@tool()
def check_jenkinsfile_syntax(jenkinsfile: str) -> str:
    """Validate a Jenkinsfile pipeline script for syntax errors."""
    client = get_jenkins_client()
    return client.check_jenkinsfile_syntax(jenkinsfile)
