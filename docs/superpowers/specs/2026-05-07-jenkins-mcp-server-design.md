# Jenkins MCP Server Design Spec

## Overview

**Package name:** `mcp-jenkins-client`
**License:** MIT
**Purpose:** Open-source, general-purpose MCP server that exposes Jenkins operations as tools for AI assistants. Built on the python-jenkins library and the FastMCP framework.

## Configuration

Single Jenkins instance per server process. Configured via environment variables:

| Variable | Required | Description |
|----------|----------|-------------|
| `JENKINS_URL` | Yes | Jenkins server URL |
| `JENKINS_USERNAME` | Yes | Jenkins username |
| `JENKINS_API_TOKEN` | Yes | Jenkins API token |

Users configure in their MCP client:
```json
{
  "mcpServers": {
    "jenkins": {
      "command": "uvx",
      "args": ["mcp-jenkins-client"],
      "env": {
        "JENKINS_URL": "https://jenkins.example.com",
        "JENKINS_USERNAME": "your-username",
        "JENKINS_API_TOKEN": "your-api-token"
      }
    }
  }
}
```

## Distribution

- **PyPI:** `pip install mcp-jenkins-client` / `uvx mcp-jenkins-client`
- **Docker:** Dockerfile included, configured via env vars

Entry point in `pyproject.toml`:
```toml
[project.scripts]
mcp-jenkins-client = "mcp_jenkins_client.server:main"
```

## Architecture

### Approach: Flat Tool Registry

Each Jenkins operation is a standalone `@mcp.tool()` function. Tools are organized into modules by category, all registered on a single FastMCP server instance.

### Project Structure

```
mcp-jenkins-client/
├── pyproject.toml
├── Dockerfile
├── README.md
├── LICENSE
├── src/
│   └── mcp_jenkins_client/
│       ├── __init__.py
│       ├── server.py           # FastMCP app, Jenkins client lifecycle, main()
│       ├── config.py           # Pydantic settings (URL, user, token)
│       └── tools/
│           ├── __init__.py     # Registers all tool modules
│           ├── jobs.py         # Job CRUD + folders
│           ├── builds.py       # Trigger, info, console, artifacts, stages, list
│           ├── nodes.py        # Node info, delete, enable/disable
│           ├── views.py        # View CRUD
│           ├── queue.py        # Queue info + cancel
│           ├── plugins.py      # Plugin info
│           └── system.py       # Server info, whoami, version, groovy, jenkinsfile
└── tests/
    └── ...
```

### Jenkins Client Access

A `get_jenkins_client()` function in `server.py` that lazily creates and caches a `jenkins.Jenkins` instance from config. Each tool module imports this function. The client is created on first use.

## Pagination Strategy

Designed for large Jenkins instances. Three patterns based on tool type:

### List Tools

Server-side pagination via Jenkins API range specifiers. Returns a standard set of fields per item.

Parameters: `offset: int = 0`, `limit: int = 50`

Uses direct Jenkins REST API calls with range specifiers in the `tree` parameter (e.g., `tree=jobs[name,url,color]{0,50}`), authenticated via the python-jenkins client's session.

Response format:
```json
{
  "items": [...],
  "offset": 0,
  "limit": 50,
  "has_more": true
}
```

### Single-Item Tools

No pagination. Always return full details for the requested item. Use python-jenkins methods directly.

### Console Output

Byte-based pagination via Jenkins progressive log API (`/logText/progressiveText`).

Parameters: `offset: int = 0`, `limit: int = 10000`

The Jenkins progressive API returns all content from the offset onward. When `limit` is specified, the server truncates the response to that many bytes before returning. This prevents overwhelming the AI client with large logs.

## Tool Inventory (47 tools: 13 + 11 + 6 + 6 + 3 + 2 + 6)

### jobs.py (13 tools)

| Tool | Parameters | Description |
|------|-----------|-------------|
| `list_jobs` | `offset`, `limit`, `folder_path?`, `recursive?` | List jobs with server-side pagination, optionally recursive into folders |
| `get_job_info` | `job_name` | Get full job details |
| `get_job_config` | `job_name` | Get job XML configuration |
| `create_job` | `job_name`, `config_xml` | Create job from XML config |
| `reconfig_job` | `job_name`, `config_xml` | Update job XML configuration |
| `copy_job` | `from_name`, `to_name` | Copy a job |
| `rename_job` | `from_name`, `to_name` | Rename a job |
| `delete_job` | `job_name` | Delete a job |
| `enable_job` | `job_name` | Enable a disabled job |
| `disable_job` | `job_name` | Disable a job |
| `job_exists` | `job_name` | Check if a job exists |
| `create_folder` | `folder_name` | Create a folder |
| `set_next_build_number` | `job_name`, `number` | Set next build number |

### builds.py (11 tools)

| Tool | Parameters | Description |
|------|-----------|-------------|
| `list_builds` | `job_name`, `offset`, `limit` | List builds for a job with pagination |
| `build_job` | `job_name`, `parameters?` | Trigger a build, returns queue item ID |
| `get_build_info` | `job_name`, `build_number` | Get full build details |
| `get_build_console_output` | `job_name`, `build_number`, `offset`, `limit` | Get console log chunk |
| `get_build_env_vars` | `job_name`, `build_number` | Get build environment variables |
| `get_build_test_report` | `job_name`, `build_number` | Get test results |
| `get_build_stages` | `job_name`, `build_number` | Get pipeline stage info (wfapi) |
| `stop_build` | `job_name`, `build_number` | Stop a running build |
| `delete_build` | `job_name`, `build_number` | Delete a build |
| `get_build_artifact` | `job_name`, `build_number`, `artifact_path` | Download a build artifact |
| `get_running_builds` | `offset`, `limit` | List all currently running builds with pagination |

### nodes.py (6 tools)

| Tool | Parameters | Description |
|------|-----------|-------------|
| `list_nodes` | `offset`, `limit` | List nodes with pagination |
| `get_node_info` | `node_name` | Get full node details |
| `get_node_config` | `node_name` | Get node XML configuration |
| `delete_node` | `node_name` | Delete a node |
| `enable_node` | `node_name` | Enable a disabled node |
| `disable_node` | `node_name`, `message?` | Disable a node with optional reason |

### views.py (6 tools)

| Tool | Parameters | Description |
|------|-----------|-------------|
| `list_views` | `offset`, `limit` | List views with pagination |
| `get_view_config` | `view_name` | Get view XML configuration |
| `create_view` | `view_name`, `config_xml` | Create a view from XML |
| `reconfig_view` | `view_name`, `config_xml` | Update view configuration |
| `delete_view` | `view_name` | Delete a view |
| `view_exists` | `view_name` | Check if a view exists |

### queue.py (3 tools)

| Tool | Parameters | Description |
|------|-----------|-------------|
| `get_queue_info` | `offset`, `limit` | List queued items with pagination |
| `get_queue_item` | `queue_id` | Get details of a queued item |
| `cancel_queue_item` | `queue_id` | Cancel a queued build |

### plugins.py (2 tools)

| Tool | Parameters | Description |
|------|-----------|-------------|
| `list_plugins` | `offset`, `limit` | List installed plugins with pagination |
| `get_plugin_info` | `plugin_name` | Get details for a specific plugin |

### system.py (6 tools)

| Tool | Parameters | Description |
|------|-----------|-------------|
| `get_server_info` | | Get Jenkins server info |
| `get_whoami` | | Get current authenticated user |
| `get_version` | | Get Jenkins version |
| `quiet_down` | | Put Jenkins into quiet mode |
| `run_groovy_script` | `script`, `node?` | Execute Groovy script on server |
| `check_jenkinsfile_syntax` | `jenkinsfile` | Validate Jenkinsfile pipeline syntax |

## Return Value Conventions

| python-jenkins return type | MCP tool returns |
|---|---|
| `dict` | JSON string via `json.dumps()` |
| `list[dict]` | JSON string via `json.dumps()` |
| `str` (XML, console output) | Raw string as-is |
| `int` (queue ID) | JSON string, e.g., `{"queue_id": 123}` |
| `bool` | JSON string, e.g., `{"result": true}` |

Paginated list tools return a wrapper object:
```json
{
  "items": [...],
  "offset": 0,
  "limit": 50,
  "has_more": true
}
```

## Error Handling

- No custom exception wrapping. python-jenkins exceptions (`JenkinsException`, `NotFoundException`, `TimeoutException`) propagate through FastMCP, which converts them into MCP error responses.
- Connection errors (wrong URL, bad credentials) surface on first tool call, not at server startup.
- No retry logic.
- No caching.

## Dependencies

- `mcp` — FastMCP framework
- `python-jenkins` — Jenkins API client
- `pydantic-settings` — Configuration from env vars
- `requests` — HTTP client (used by python-jenkins, also used directly for paginated calls)

## Out of Scope (Future)

- SSL/certificate configuration
- Multi-instance support
- Blue Ocean REST API integration
- Credential management tools
- Promotion management tools
- Plugin installation tool
- WebSocket-based build log streaming
