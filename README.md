# mcp-jenkins-client

An open-source [MCP](https://modelcontextprotocol.io/) server that exposes Jenkins CI/CD operations as tools for AI assistants. Built on [python-jenkins](https://python-jenkins.readthedocs.io/) and [FastMCP](https://github.com/modelcontextprotocol/python-sdk).

## Installation

Install from source with uv, or build a Docker image. Both start from a clone.

### From source (uv)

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

### Docker

Requires Docker. Python and uv are not needed.

```bash
git clone <repo-url> mcp-jenkins-client
cd mcp-jenkins-client
docker build -t mcp-jenkins-client .
```

The image is not published anywhere, so build it yourself. After `git pull`, rebuild it to update.

## Configuration

Set the following environment variables:

| Variable | Required | Description |
|----------|----------|-------------|
| `JENKINS_URL` | Yes | Jenkins server URL |
| `JENKINS_USERNAME` | Yes | Jenkins username |
| `JENKINS_API_TOKEN` | Yes | Jenkins API token |
| `JENKINS_TIMEOUT` | No | Per-request HTTP timeout in seconds (default `60`) |

### Claude Desktop / Claude Code

Add to your MCP client configuration. For a uv install, use the path to your checkout:

```json
{
  "mcpServers": {
    "jenkins": {
      "command": "uv",
      "args": ["--directory", "/path/to/mcp-jenkins-client", "run", "mcp-jenkins-client"],
      "env": {
        "JENKINS_URL": "https://jenkins.example.com",
        "JENKINS_USERNAME": "your-username",
        "JENKINS_API_TOKEN": "your-api-token"
      }
    }
  }
}
```

For the Docker image, the client starts a container for each session:

```json
{
  "mcpServers": {
    "jenkins": {
      "command": "docker",
      "args": [
        "run", "-i", "--rm",
        "-e", "JENKINS_URL", "-e", "JENKINS_USERNAME", "-e", "JENKINS_API_TOKEN",
        "mcp-jenkins-client"
      ],
      "env": {
        "JENKINS_URL": "https://jenkins.example.com",
        "JENKINS_USERNAME": "your-username",
        "JENKINS_API_TOKEN": "your-api-token"
      }
    }
  }
}
```

- `-i` is required: the server talks to the client over stdin and stdout.
- `-e NAME` without a value passes the variable from `env` into the container, so the token stays out of the command line. Add `"-e", "JENKINS_TIMEOUT"` to pass the optional timeout.
- Inside the container, `localhost` is the container itself. For a Jenkins on your own machine, use `http://host.docker.internal:8080` (on Linux, also add `"--add-host=host.docker.internal:host-gateway"` to `args`).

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
`get_build_console_output` to read around it. The offset is never after its line,
but may sit up to `offset_slack` bytes before it — 0 unless the log mixes Windows
and Linux line endings — so read with `limit` of at least `offset_slack` plus what
you need.

## License

MIT — see [LICENSE](LICENSE).
