# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request


@mcp.tool()
def list_plugins(offset: int = 0, limit: int = 50) -> str:
    """List installed Jenkins plugins with server-side pagination. Start with a small limit and paginate — Jenkins instances often have 100+ plugins installed."""
    return json.dumps(
        paginated_request(
            path="pluginManager",
            list_field="plugins",
            tree_fields="shortName,longName,version,active,enabled",
            offset=offset,
            limit=limit,
        )
    )


@mcp.tool()
def get_plugin_info(plugin_name: str) -> str:
    """Get full details for a specific installed Jenkins plugin."""
    client = get_jenkins_client()
    return json.dumps(client.get_plugin_info(plugin_name))
