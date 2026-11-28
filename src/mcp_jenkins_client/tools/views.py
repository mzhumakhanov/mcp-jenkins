# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request


@mcp.tool()
def list_views(offset: int = 0, limit: int = 50) -> str:
    """List Jenkins views with server-side pagination. Start with a small limit and paginate as needed."""
    return json.dumps(
        paginated_request(
            path="",
            list_field="views",
            tree_fields="name,url",
            offset=offset,
            limit=limit,
        )
    )


@mcp.tool()
def get_view_config(view_name: str) -> str:
    """Get the XML configuration of a Jenkins view."""
    client = get_jenkins_client()
    return client.get_view_config(view_name)


@mcp.tool()
def create_view(view_name: str, config_xml: str) -> str:
    """Create a new Jenkins view from an XML configuration string."""
    client = get_jenkins_client()
    client.create_view(view_name, config_xml)
    return json.dumps({"result": True})


@mcp.tool()
def reconfig_view(view_name: str, config_xml: str) -> str:
    """Update the XML configuration of an existing Jenkins view."""
    client = get_jenkins_client()
    client.reconfig_view(view_name, config_xml)
    return json.dumps({"result": True})


@mcp.tool()
def delete_view(view_name: str) -> str:
    """Permanently delete a Jenkins view."""
    client = get_jenkins_client()
    client.delete_view(view_name)
    return json.dumps({"result": True})


@mcp.tool()
def view_exists(view_name: str) -> str:
    """Check whether a Jenkins view exists."""
    client = get_jenkins_client()
    return json.dumps({"exists": client.view_exists(view_name)})
