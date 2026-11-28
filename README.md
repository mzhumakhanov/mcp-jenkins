# mcp-jenkins-client

An open-source [MCP](https://modelcontextprotocol.io/) server that exposes Jenkins CI/CD operations as tools for AI assistants. Built on [python-jenkins](https://python-jenkins.readthedocs.io/) and [FastMCP](https://github.com/modelcontextprotocol/python-sdk).

## Installation

```bash
pip install mcp-jenkins-client
```

Or with `uvx`:

```bash
uvx mcp-jenkins-client
```

### From source

Requires Python 3.10+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone <repo-url> mcp-jenkins-client
cd mcp-jenkins-client
uv sync                       # creates .venv and installs the server
uv run mcp-jenkins-client     # starts the server on stdio (needs the variables below)
```

To work on it, install the test dependencies and run the suite:

```bash
uv sync --extra dev
uv run pytest
```

Without uv: `python -m venv .venv && .venv/bin/pip install -e ".[dev]"`.

## Configuration

Set the following environment variables:

| Variable | Required | Description |
|----------|----------|-------------|
| `JENKINS_URL` | Yes | Jenkins server URL |
| `JENKINS_USERNAME` | Yes | Jenkins username |
| `JENKINS_API_TOKEN` | Yes | Jenkins API token |
| `JENKINS_TIMEOUT` | No | Per-request HTTP timeout in seconds (default `60`) |

### Claude Desktop / Claude Code

Add to your MCP client configuration:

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

For a source checkout, point the client at it instead:

```json
"command": "uv",
"args": ["--directory", "/path/to/mcp-jenkins-client", "run", "mcp-jenkins-client"],
```

### Docker

```bash
docker build -t mcp-jenkins-client .
docker run -i --rm -e JENKINS_URL=https://jenkins.example.com \
           -e JENKINS_USERNAME=your-username \
           -e JENKINS_API_TOKEN=your-api-token \
           mcp-jenkins-client
```

## Available Tools (54)

### Jobs (14 tools)
- `list_jobs` — List jobs with server-side pagination
- `get_job_info` — Get full job details
- `get_job_config` — Get job XML configuration
- `create_job` — Create a job from XML config
- `reconfig_job` — Update job configuration
- `copy_job` — Copy a job
- `rename_job` — Rename a job
- `delete_job` — Delete a job
- `enable_job` — Enable a disabled job
- `disable_job` — Disable a job
- `job_exists` — Check if a job exists
- `create_folder` — Create a folder
- `set_next_build_number` — Set next build number
- `search_jobs` — Search jobs by regex across all folder depths

### Builds (16 tools)
- `list_builds` — List builds for a job with pagination (optionally with each build's result and parameters)
- `build_job` — Trigger a build (auto-routes parameterized jobs to `buildWithParameters`; on a multibranch project, starts a branch scan)
- `get_build_info` — Get full build details
- `get_build_status` — Get just result/building/duration — cheap, use for polling
- `wait_for_build` — Block until a build finishes (bounded, default 300s)
- `get_build_console_output` — Read a byte range of the console log
- `search_build_console` — Regex-search the console log, with context lines
- `get_build_stages` — Get pipeline stage info
- `get_stage_log` — Read one pipeline stage's log
- `get_failed_stage_log` — Jump straight to the tail of the first failed stage
- `get_build_env_vars` — Get build environment variables
- `get_build_test_report` — Get test results
- `stop_build` — Stop a running build (escalates `/stop` → `/term` → `/kill`)
- `delete_build` — Delete a build
- `get_build_artifact` — Download a build artifact
- `get_running_builds` — List running builds

### Nodes (6 tools)
- `list_nodes` — List agent nodes with pagination
- `get_node_info` — Get node details
- `get_node_config` — Get node XML configuration
- `delete_node` — Delete a node
- `enable_node` — Enable a node
- `disable_node` — Disable a node

### Views (6 tools)
- `list_views` — List views with pagination
- `get_view_config` — Get view XML configuration
- `create_view` — Create a view
- `reconfig_view` — Update view configuration
- `delete_view` — Delete a view
- `view_exists` — Check if a view exists

### Queue (4 tools)
- `get_queue_info` — List queued items with pagination
- `get_queue_item` — Get queued item details
- `wait_for_queue_item` — Wait for a queued item to start, return its build number
- `cancel_queue_item` — Cancel a queued build

### Plugins (2 tools)
- `list_plugins` — List installed plugins with pagination
- `get_plugin_info` — Get plugin details

### System (6 tools)
- `get_server_info` — Get Jenkins server info
- `get_whoami` — Get current user info
- `get_version` — Get Jenkins version
- `quiet_down` — Prepare Jenkins for shutdown
- `run_groovy_script` — Execute Groovy script
- `check_jenkinsfile_syntax` — Validate Jenkinsfile syntax

## Typical workflow

```
build_job          → queue_id
wait_for_queue_item → build_number
wait_for_build      → result
get_failed_stage_log   (or search_build_console for a specific pattern)
```

## Pagination

List tools support server-side pagination with `offset` and `limit` parameters:

```
Use list_jobs with offset=0, limit=10 to get the first 10 jobs
```

Console output supports byte-based pagination, capped at 100 KB per call:

```
Use get_build_console_output with offset=0, limit=5000 to read the first 5KB
```

Build logs routinely reach hundreds of megabytes. Don't scan them with offsets —
search them:

```
Use search_build_console with pattern='ERROR|Traceback|FAILED' to find failures
```

Each match reports a `byte_offset` you can pass back to
`get_build_console_output` to read around it.

## License

MIT — see [LICENSE](LICENSE).
