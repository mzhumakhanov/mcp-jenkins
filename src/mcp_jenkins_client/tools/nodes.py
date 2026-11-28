# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request


@mcp.tool()
def list_nodes(offset: int = 0, limit: int = 50) -> str:
    """List Jenkins agent nodes with server-side pagination. Start with a small limit (10-20) and paginate — large instances may have hundreds of nodes."""
    return json.dumps(
        paginated_request(
            path="computer",
            list_field="computer",
            tree_fields="displayName,offline,idle,numExecutors",
            offset=offset,
            limit=limit,
        )
    )


@mcp.tool()
def get_node_info(node_name: str) -> str:
    """Get full details for a Jenkins agent node."""
    client = get_jenkins_client()
    return json.dumps(client.get_node_info(node_name))


@mcp.tool()
def get_node_config(node_name: str) -> str:
    """Get the XML configuration of a Jenkins agent node."""
    client = get_jenkins_client()
    return client.get_node_config(node_name)


@mcp.tool()
def delete_node(node_name: str) -> str:
    """Permanently delete a Jenkins agent node."""
    client = get_jenkins_client()
    client.delete_node(node_name)
    return json.dumps({"result": True})


@mcp.tool()
def enable_node(node_name: str) -> str:
    """Enable a disabled Jenkins agent node."""
    client = get_jenkins_client()
    client.enable_node(node_name)
    return json.dumps({"result": True})


@mcp.tool()
def disable_node(node_name: str, message: str = "") -> str:
    """Disable a Jenkins agent node with an optional reason message."""
    client = get_jenkins_client()
    client.disable_node(node_name, msg=message)
    return json.dumps({"result": True})
