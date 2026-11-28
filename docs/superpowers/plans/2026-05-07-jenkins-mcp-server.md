# Jenkins MCP Server Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `mcp-jenkins-client`, an open-source MCP server exposing 47 Jenkins tools via FastMCP and python-jenkins.

**Architecture:** Flat tool registry — each Jenkins operation is a `@mcp.tool()` function in a category module. Paginated list tools use direct Jenkins REST API calls with `tree` range specifiers. Single-item tools use python-jenkins directly. Console output uses the progressive log API.

**Tech Stack:** Python 3.10+, FastMCP (`mcp`), python-jenkins, pydantic-settings, requests, pytest

---

## File Map

```
mcp-jenkins-client/
├── pyproject.toml                          # Package config, deps, entry point
├── Dockerfile                              # Multi-stage container build
├── LICENSE                                 # MIT
├── README.md                               # Installation, config, usage
├── .gitignore
├── src/
│   └── mcp_jenkins_client/
│       ├── __init__.py                     # Package marker
│       ├── config.py                       # Pydantic settings from env vars
│       ├── server.py                       # FastMCP app, Jenkins client, main()
│       ├── pagination.py                   # Server-side pagination + URL helpers
│       └── tools/
│           ├── __init__.py                 # Imports all tool modules to register them
│           ├── system.py                   # 6 tools: server info, version, whoami, quiet, groovy, jenkinsfile
│           ├── jobs.py                     # 13 tools: list, CRUD, folders, enable/disable
│           ├── builds.py                   # 11 tools: list, trigger, info, console, stages, artifacts
│           ├── nodes.py                    # 6 tools: list, info, config, delete, enable/disable
│           ├── views.py                    # 6 tools: list, CRUD
│           ├── queue.py                    # 3 tools: list, item detail, cancel
│           └── plugins.py                  # 2 tools: list, info
├── tests/
│   ├── conftest.py                         # Shared mock_client fixture
│   ├── test_config.py
│   ├── test_server.py
│   ├── test_pagination.py
│   ├── test_tools_system.py
│   ├── test_tools_jobs.py
│   ├── test_tools_builds.py
│   ├── test_tools_nodes.py
│   ├── test_tools_views.py
│   ├── test_tools_queue.py
│   └── test_tools_plugins.py
```

---

### Task 1: Project Scaffolding

**Files:**
- Create: `pyproject.toml`
- Create: `LICENSE`
- Create: `.gitignore`
- Create: `src/mcp_jenkins_client/__init__.py`

- [ ] **Step 1: Initialize git repo**

```bash
cd mcp-jenkins
git init
```

- [ ] **Step 2: Create pyproject.toml**

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "mcp-jenkins-client"
version = "0.1.0"
description = "MCP server for Jenkins CI/CD integration via python-jenkins"
readme = "README.md"
license = "MIT"
requires-python = ">=3.10"
dependencies = [
    "mcp>=1.0.0",
    "python-jenkins>=1.8.0",
    "pydantic-settings>=2.0.0",
    "requests>=2.28.0",
]

[project.scripts]
mcp-jenkins-client = "mcp_jenkins_client.server:main"

[dependency-groups]
dev = [
    "pytest>=8.0.0",
]

[tool.pytest.ini_options]
testpaths = ["tests"]
```

- [ ] **Step 3: Create LICENSE (MIT)**

```text
MIT License

Copyright (c) 2026 mcp-jenkins-client contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

- [ ] **Step 4: Create .gitignore**

```text
__pycache__/
*.pyc
*.egg-info/
dist/
build/
.venv/
.env
*.egg
.pytest_cache/
```

- [ ] **Step 5: Create package __init__.py**

```bash
mkdir -p src/mcp_jenkins_client/tools
mkdir -p tests
```

Create empty `src/mcp_jenkins_client/__init__.py`.

- [ ] **Step 6: Install project in dev mode**

```bash
pip install -e ".[dev]"
```

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml LICENSE .gitignore src/mcp_jenkins_client/__init__.py
git commit -m "feat: project scaffolding with pyproject.toml and MIT license"
```

---

### Task 2: Config Module

**Files:**
- Create: `src/mcp_jenkins_client/config.py`
- Create: `tests/test_config.py`

- [ ] **Step 1: Write the failing test**

`tests/test_config.py`:
```python
import os
from mcp_jenkins_client.config import Settings


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.setenv("JENKINS_USERNAME", "admin")
    monkeypatch.setenv("JENKINS_API_TOKEN", "secret123")
    settings = Settings()
    assert settings.jenkins_url == "http://jenkins.example.com"
    assert settings.jenkins_username == "admin"
    assert settings.jenkins_api_token == "secret123"


def test_settings_missing_url_raises(monkeypatch):
    monkeypatch.delenv("JENKINS_URL", raising=False)
    monkeypatch.delenv("JENKINS_USERNAME", raising=False)
    monkeypatch.delenv("JENKINS_API_TOKEN", raising=False)
    try:
        Settings()
        assert False, "Should have raised"
    except Exception:
        pass
```

- [ ] **Step 2: Run test to verify it fails**

```bash
pytest tests/test_config.py -v
```

Expected: FAIL with `ModuleNotFoundError` or `ImportError`.

- [ ] **Step 3: Write implementation**

`src/mcp_jenkins_client/config.py`:
```python
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    jenkins_url: str
    jenkins_username: str
    jenkins_api_token: str
```

- [ ] **Step 4: Run test to verify it passes**

```bash
pytest tests/test_config.py -v
```

Expected: 2 PASSED.

- [ ] **Step 5: Commit**

```bash
git add src/mcp_jenkins_client/config.py tests/test_config.py
git commit -m "feat: config module with pydantic-settings"
```

---

### Task 3: Server Core

**Files:**
- Create: `src/mcp_jenkins_client/server.py`
- Create: `tests/test_server.py`
- Create: `tests/conftest.py`

- [ ] **Step 1: Write the failing test**

`tests/test_server.py`:
```python
from unittest.mock import patch, MagicMock
from mcp_jenkins_client.server import get_jenkins_client, mcp, reset_client


def test_get_jenkins_client_creates_client(monkeypatch):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.setenv("JENKINS_USERNAME", "admin")
    monkeypatch.setenv("JENKINS_API_TOKEN", "secret123")
    reset_client()
    with patch("mcp_jenkins_client.server.jenkins.Jenkins") as mock_jenkins:
        mock_jenkins.return_value = MagicMock()
        client = get_jenkins_client()
        mock_jenkins.assert_called_once_with(
            "http://jenkins.example.com",
            username="admin",
            password="secret123",
        )
        assert client is mock_jenkins.return_value


def test_get_jenkins_client_caches(monkeypatch):
    monkeypatch.setenv("JENKINS_URL", "http://jenkins.example.com")
    monkeypatch.setenv("JENKINS_USERNAME", "admin")
    monkeypatch.setenv("JENKINS_API_TOKEN", "secret123")
    reset_client()
    with patch("mcp_jenkins_client.server.jenkins.Jenkins") as mock_jenkins:
        mock_jenkins.return_value = MagicMock()
        client1 = get_jenkins_client()
        client2 = get_jenkins_client()
        assert client1 is client2
        mock_jenkins.assert_called_once()


def test_mcp_instance_exists():
    assert mcp is not None
    assert mcp.name == "mcp-jenkins-client"
```

- [ ] **Step 2: Run test to verify it fails**

```bash
pytest tests/test_server.py -v
```

Expected: FAIL with `ImportError`.

- [ ] **Step 3: Write implementation**

`src/mcp_jenkins_client/server.py`:
```python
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
```

- [ ] **Step 4: Create conftest.py with shared fixture**

`tests/conftest.py`:
```python
import pytest
from unittest.mock import MagicMock


@pytest.fixture
def mock_client(monkeypatch):
    client = MagicMock()
    client.server = "http://jenkins.example.com"
    import mcp_jenkins_client.server as server_module
    monkeypatch.setattr(server_module, "_jenkins_client", client)
    return client
```

- [ ] **Step 5: Run test to verify it passes**

```bash
pytest tests/test_server.py -v
```

Expected: 3 PASSED.

- [ ] **Step 6: Commit**

```bash
git add src/mcp_jenkins_client/server.py tests/test_server.py tests/conftest.py
git commit -m "feat: server core with FastMCP and Jenkins client lifecycle"
```

---

### Task 4: Pagination Utility

**Files:**
- Create: `src/mcp_jenkins_client/pagination.py`
- Create: `tests/test_pagination.py`

- [ ] **Step 1: Write the failing test**

`tests/test_pagination.py`:
```python
import json
from unittest.mock import MagicMock
from mcp_jenkins_client.pagination import paginated_request, build_job_url_path


def test_build_job_url_path_simple():
    assert build_job_url_path("my-job") == "job/my-job"


def test_build_job_url_path_nested():
    assert build_job_url_path("folder1/folder2/my-job") == "job/folder1/job/folder2/job/my-job"


def test_build_job_url_path_special_chars():
    result = build_job_url_path("my folder/my job")
    assert result == "job/my%20folder/job/my%20job"


def test_paginated_request(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "jobs": [
            {"name": "job1", "url": "http://jenkins/job/job1", "color": "blue"},
            {"name": "job2", "url": "http://jenkins/job/job2", "color": "red"},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response

    result = paginated_request(
        path="",
        list_field="jobs",
        tree_fields="name,url,color",
        offset=0,
        limit=50,
    )

    assert len(result["items"]) == 2
    assert result["items"][0]["name"] == "job1"
    assert result["offset"] == 0
    assert result["limit"] == 50
    assert result["has_more"] is False


def test_paginated_request_has_more(mock_client):
    mock_response = MagicMock()
    jobs = [{"name": f"job{i}"} for i in range(10)]
    mock_response.text = json.dumps({"jobs": jobs})
    mock_client.jenkins_request.return_value = mock_response

    result = paginated_request(
        path="",
        list_field="jobs",
        tree_fields="name",
        offset=0,
        limit=10,
    )

    assert result["has_more"] is True


def test_paginated_request_with_path(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({"builds": []})
    mock_client.jenkins_request.return_value = mock_response

    paginated_request(
        path="job/my-job",
        list_field="builds",
        tree_fields="number,result",
        offset=5,
        limit=20,
    )

    call_args = mock_client.jenkins_request.call_args
    prepared = call_args[0][0]
    assert "job/my-job/api/json" in prepared.url
    assert "builds" in prepared.url
    assert "{5,25}" in prepared.url
```

- [ ] **Step 2: Run test to verify it fails**

```bash
pytest tests/test_pagination.py -v
```

Expected: FAIL with `ImportError`.

- [ ] **Step 3: Write implementation**

`src/mcp_jenkins_client/pagination.py`:
```python
import json
from urllib.parse import quote

import requests

from mcp_jenkins_client.server import get_jenkins_client


def build_job_url_path(name: str) -> str:
    parts = name.strip("/").split("/")
    return "/".join(f"job/{quote(p, safe='')}" for p in parts)


def paginated_request(
    path: str,
    list_field: str,
    tree_fields: str,
    offset: int = 0,
    limit: int = 50,
) -> dict:
    client = get_jenkins_client()
    base_url = client.server.rstrip("/")
    if path:
        url = f"{base_url}/{path}/api/json"
    else:
        url = f"{base_url}/api/json"

    tree = f"{list_field}[{tree_fields}]{{{offset},{offset + limit}}}"
    req = requests.Request("GET", url, params={"tree": tree})
    response = client.jenkins_request(req.prepare())
    data = json.loads(response.text)
    items = data.get(list_field, [])

    return {
        "items": items,
        "offset": offset,
        "limit": limit,
        "has_more": len(items) == limit,
    }
```

- [ ] **Step 4: Run test to verify it passes**

```bash
pytest tests/test_pagination.py -v
```

Expected: 5 PASSED.

- [ ] **Step 5: Commit**

```bash
git add src/mcp_jenkins_client/pagination.py tests/test_pagination.py
git commit -m "feat: server-side pagination utility with tree range specifiers"
```

---

### Task 5: System Tools (6 tools)

**Files:**
- Create: `src/mcp_jenkins_client/tools/__init__.py`
- Create: `src/mcp_jenkins_client/tools/system.py`
- Create: `tests/test_tools_system.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_tools_system.py`:
```python
import json
from mcp_jenkins_client.tools.system import (
    get_server_info,
    get_whoami,
    get_version,
    quiet_down,
    run_groovy_script,
    check_jenkinsfile_syntax,
)


def test_get_server_info(mock_client):
    mock_client.get_info.return_value = {"mode": "NORMAL", "nodeDescription": "master"}
    result = json.loads(get_server_info())
    assert result["mode"] == "NORMAL"
    mock_client.get_info.assert_called_once()


def test_get_whoami(mock_client):
    mock_client.get_whoami.return_value = {"fullName": "admin", "id": "admin"}
    result = json.loads(get_whoami())
    assert result["fullName"] == "admin"
    mock_client.get_whoami.assert_called_once()


def test_get_version(mock_client):
    mock_client.get_version.return_value = "2.450"
    result = get_version()
    assert result == "2.450"
    mock_client.get_version.assert_called_once()


def test_quiet_down(mock_client):
    result = json.loads(quiet_down())
    assert result["result"] is True
    mock_client.quiet_down.assert_called_once()


def test_run_groovy_script(mock_client):
    mock_client.run_script.return_value = "hello world"
    result = run_groovy_script(script='println "hello world"')
    assert result == "hello world"
    mock_client.run_script.assert_called_once_with('println "hello world"', node=None)


def test_run_groovy_script_on_node(mock_client):
    mock_client.run_script.return_value = "result"
    result = run_groovy_script(script="script", node="agent1")
    mock_client.run_script.assert_called_once_with("script", node="agent1")
    assert result == "result"


def test_check_jenkinsfile_syntax(mock_client):
    mock_client.check_jenkinsfile_syntax.return_value = "Jenkinsfile successfully validated."
    result = check_jenkinsfile_syntax(jenkinsfile='pipeline { agent any; stages { stage("Build") { steps { echo "hi" } } } }')
    assert "successfully" in result
    mock_client.check_jenkinsfile_syntax.assert_called_once()
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
pytest tests/test_tools_system.py -v
```

Expected: FAIL with `ImportError`.

- [ ] **Step 3: Create tools package init**

`src/mcp_jenkins_client/tools/__init__.py`:
```python
from mcp_jenkins_client.tools import system  # noqa: F401
```

This will be extended as we add more tool modules.

- [ ] **Step 4: Write implementation**

`src/mcp_jenkins_client/tools/system.py`:
```python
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
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_tools_system.py -v
```

Expected: 7 PASSED.

- [ ] **Step 6: Commit**

```bash
git add src/mcp_jenkins_client/tools/__init__.py src/mcp_jenkins_client/tools/system.py tests/test_tools_system.py
git commit -m "feat: system tools - server info, version, whoami, groovy, jenkinsfile"
```

---

### Task 6: Jobs Tools (13 tools)

**Files:**
- Create: `src/mcp_jenkins_client/tools/jobs.py`
- Create: `tests/test_tools_jobs.py`
- Modify: `src/mcp_jenkins_client/tools/__init__.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_tools_jobs.py`:
```python
import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.jobs import (
    list_jobs,
    get_job_info,
    get_job_config,
    create_job,
    reconfig_job,
    copy_job,
    rename_job,
    delete_job,
    enable_job,
    disable_job,
    job_exists,
    create_folder,
    set_next_build_number,
)


def test_list_jobs_default(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "jobs": [
            {"name": "job1", "url": "http://j/job/job1", "color": "blue", "fullName": "job1"},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(list_jobs())
    assert len(result["items"]) == 1
    assert result["items"][0]["name"] == "job1"
    assert result["offset"] == 0
    assert result["limit"] == 50


def test_list_jobs_with_folder(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({"jobs": []})
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(list_jobs(folder_path="my-folder"))
    call_args = mock_client.jenkins_request.call_args
    prepared = call_args[0][0]
    assert "job/my-folder/api/json" in prepared.url


def test_list_jobs_recursive(mock_client):
    mock_client.get_all_jobs.return_value = [
        {"name": f"job{i}", "fullname": f"job{i}"} for i in range(10)
    ]
    result = json.loads(list_jobs(recursive=True, offset=2, limit=3))
    assert len(result["items"]) == 3
    assert result["offset"] == 2
    assert result["has_more"] is True


def test_get_job_info(mock_client):
    mock_client.get_job_info.return_value = {
        "name": "my-job",
        "color": "blue",
        "lastBuild": {"number": 42},
    }
    result = json.loads(get_job_info(job_name="my-job"))
    assert result["name"] == "my-job"
    mock_client.get_job_info.assert_called_once_with("my-job")


def test_get_job_config(mock_client):
    mock_client.get_job_config.return_value = "<project><description>test</description></project>"
    result = get_job_config(job_name="my-job")
    assert "<project>" in result
    mock_client.get_job_config.assert_called_once_with("my-job")


def test_create_job(mock_client):
    config = "<project></project>"
    result = json.loads(create_job(job_name="new-job", config_xml=config))
    assert result["result"] is True
    mock_client.create_job.assert_called_once_with("new-job", config)


def test_reconfig_job(mock_client):
    config = "<project><description>updated</description></project>"
    result = json.loads(reconfig_job(job_name="my-job", config_xml=config))
    assert result["result"] is True
    mock_client.reconfig_job.assert_called_once_with("my-job", config)


def test_copy_job(mock_client):
    result = json.loads(copy_job(from_name="job-a", to_name="job-b"))
    assert result["result"] is True
    mock_client.copy_job.assert_called_once_with("job-a", "job-b")


def test_rename_job(mock_client):
    result = json.loads(rename_job(from_name="old-name", to_name="new-name"))
    assert result["result"] is True
    mock_client.rename_job.assert_called_once_with("old-name", "new-name")


def test_delete_job(mock_client):
    result = json.loads(delete_job(job_name="my-job"))
    assert result["result"] is True
    mock_client.delete_job.assert_called_once_with("my-job")


def test_enable_job(mock_client):
    result = json.loads(enable_job(job_name="my-job"))
    assert result["result"] is True
    mock_client.enable_job.assert_called_once_with("my-job")


def test_disable_job(mock_client):
    result = json.loads(disable_job(job_name="my-job"))
    assert result["result"] is True
    mock_client.disable_job.assert_called_once_with("my-job")


def test_job_exists_true(mock_client):
    mock_client.job_exists.return_value = True
    result = json.loads(job_exists(job_name="my-job"))
    assert result["exists"] is True


def test_job_exists_false(mock_client):
    mock_client.job_exists.return_value = False
    result = json.loads(job_exists(job_name="nope"))
    assert result["exists"] is False


def test_create_folder(mock_client):
    result = json.loads(create_folder(folder_name="my-folder"))
    assert result["result"] is True
    mock_client.create_folder.assert_called_once_with("my-folder")


def test_set_next_build_number(mock_client):
    result = json.loads(set_next_build_number(job_name="my-job", number=100))
    assert result["result"] is True
    mock_client.set_next_build_number.assert_called_once_with("my-job", 100)
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
pytest tests/test_tools_jobs.py -v
```

Expected: FAIL with `ImportError`.

- [ ] **Step 3: Write implementation**

`src/mcp_jenkins_client/tools/jobs.py`:
```python
import json

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request, build_job_url_path


@mcp.tool()
def list_jobs(
    offset: int = 0,
    limit: int = 50,
    folder_path: str | None = None,
    recursive: bool = False,
) -> str:
    """List Jenkins jobs with server-side pagination. Use folder_path to list jobs in a specific folder. Set recursive=True to list all jobs across all folders (uses client-side pagination)."""
    if recursive:
        client = get_jenkins_client()
        all_jobs = client.get_all_jobs(folder_depth=10)
        page = all_jobs[offset : offset + limit]
        return json.dumps({
            "items": page,
            "offset": offset,
            "limit": limit,
            "has_more": offset + limit < len(all_jobs),
        })

    path = build_job_url_path(folder_path) if folder_path else ""
    return json.dumps(
        paginated_request(
            path=path,
            list_field="jobs",
            tree_fields="name,url,color,fullName",
            offset=offset,
            limit=limit,
        )
    )


@mcp.tool()
def get_job_info(job_name: str) -> str:
    """Get full details for a Jenkins job including status, health, and build history."""
    client = get_jenkins_client()
    return json.dumps(client.get_job_info(job_name))


@mcp.tool()
def get_job_config(job_name: str) -> str:
    """Get the XML configuration of a Jenkins job."""
    client = get_jenkins_client()
    return client.get_job_config(job_name)


@mcp.tool()
def create_job(job_name: str, config_xml: str) -> str:
    """Create a new Jenkins job from an XML configuration string."""
    client = get_jenkins_client()
    client.create_job(job_name, config_xml)
    return json.dumps({"result": True})


@mcp.tool()
def reconfig_job(job_name: str, config_xml: str) -> str:
    """Update the XML configuration of an existing Jenkins job."""
    client = get_jenkins_client()
    client.reconfig_job(job_name, config_xml)
    return json.dumps({"result": True})


@mcp.tool()
def copy_job(from_name: str, to_name: str) -> str:
    """Copy a Jenkins job to a new name."""
    client = get_jenkins_client()
    client.copy_job(from_name, to_name)
    return json.dumps({"result": True})


@mcp.tool()
def rename_job(from_name: str, to_name: str) -> str:
    """Rename an existing Jenkins job."""
    client = get_jenkins_client()
    client.rename_job(from_name, to_name)
    return json.dumps({"result": True})


@mcp.tool()
def delete_job(job_name: str) -> str:
    """Permanently delete a Jenkins job."""
    client = get_jenkins_client()
    client.delete_job(job_name)
    return json.dumps({"result": True})


@mcp.tool()
def enable_job(job_name: str) -> str:
    """Enable a disabled Jenkins job."""
    client = get_jenkins_client()
    client.enable_job(job_name)
    return json.dumps({"result": True})


@mcp.tool()
def disable_job(job_name: str) -> str:
    """Disable a Jenkins job, preventing builds from running."""
    client = get_jenkins_client()
    client.disable_job(job_name)
    return json.dumps({"result": True})


@mcp.tool()
def job_exists(job_name: str) -> str:
    """Check whether a Jenkins job exists."""
    client = get_jenkins_client()
    return json.dumps({"exists": client.job_exists(job_name)})


@mcp.tool()
def create_folder(folder_name: str) -> str:
    """Create a new folder in Jenkins for organizing jobs."""
    client = get_jenkins_client()
    client.create_folder(folder_name)
    return json.dumps({"result": True})


@mcp.tool()
def set_next_build_number(job_name: str, number: int) -> str:
    """Set the next build number for a Jenkins job."""
    client = get_jenkins_client()
    client.set_next_build_number(job_name, number)
    return json.dumps({"result": True})
```

- [ ] **Step 4: Update tools __init__.py**

`src/mcp_jenkins_client/tools/__init__.py`:
```python
from mcp_jenkins_client.tools import system  # noqa: F401
from mcp_jenkins_client.tools import jobs  # noqa: F401
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_tools_jobs.py -v
```

Expected: 16 PASSED.

- [ ] **Step 6: Commit**

```bash
git add src/mcp_jenkins_client/tools/jobs.py src/mcp_jenkins_client/tools/__init__.py tests/test_tools_jobs.py
git commit -m "feat: jobs tools - list, CRUD, folders, enable/disable"
```

---

### Task 7: Builds Tools (11 tools)

**Files:**
- Create: `src/mcp_jenkins_client/tools/builds.py`
- Create: `tests/test_tools_builds.py`
- Modify: `src/mcp_jenkins_client/tools/__init__.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_tools_builds.py`:
```python
import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.builds import (
    list_builds,
    build_job,
    get_build_info,
    get_build_console_output,
    get_build_env_vars,
    get_build_test_report,
    get_build_stages,
    stop_build,
    delete_build,
    get_build_artifact,
    get_running_builds,
)


def test_list_builds(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "builds": [
            {"number": 10, "result": "SUCCESS", "url": "http://j/job/x/10/"},
            {"number": 9, "result": "FAILURE", "url": "http://j/job/x/9/"},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(list_builds(job_name="my-job"))
    assert len(result["items"]) == 2
    assert result["items"][0]["number"] == 10


def test_build_job_no_params(mock_client):
    mock_client.build_job.return_value = 42
    result = json.loads(build_job(job_name="my-job"))
    assert result["queue_id"] == 42
    mock_client.build_job.assert_called_once_with("my-job", parameters=None)


def test_build_job_with_params(mock_client):
    mock_client.build_job.return_value = 99
    params = {"BRANCH": "main", "DEPLOY": "true"}
    result = json.loads(build_job(job_name="my-job", parameters=params))
    assert result["queue_id"] == 99
    mock_client.build_job.assert_called_once_with("my-job", parameters=params)


def test_get_build_info(mock_client):
    mock_client.get_build_info.return_value = {
        "number": 42,
        "result": "SUCCESS",
        "duration": 12345,
    }
    result = json.loads(get_build_info(job_name="my-job", build_number=42))
    assert result["number"] == 42
    assert result["result"] == "SUCCESS"
    mock_client.get_build_info.assert_called_once_with("my-job", 42)


def test_get_build_console_output(mock_client):
    mock_response = MagicMock()
    mock_response.text = "line1\nline2\nline3\n"
    mock_response.headers = {"X-Text-Size": "20", "X-More-Data": "false"}
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(get_build_console_output(job_name="my-job", build_number=1))
    assert "line1" in result["output"]
    assert result["offset"] == 0
    assert isinstance(result["total_size"], int)


def test_get_build_console_output_with_limit(mock_client):
    mock_response = MagicMock()
    mock_response.text = "a" * 500
    mock_response.headers = {"X-Text-Size": "500", "X-More-Data": "false"}
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(
        get_build_console_output(job_name="my-job", build_number=1, limit=100)
    )
    assert len(result["output"]) == 100
    assert result["has_more"] is True


def test_get_build_env_vars(mock_client):
    mock_client.get_build_env_vars.return_value = {
        "envMap": {"BUILD_NUMBER": "42", "JOB_NAME": "my-job"}
    }
    result = json.loads(get_build_env_vars(job_name="my-job", build_number=42))
    assert result["envMap"]["BUILD_NUMBER"] == "42"


def test_get_build_test_report(mock_client):
    mock_client.get_build_test_report.return_value = {
        "failCount": 1,
        "passCount": 99,
        "skipCount": 0,
    }
    result = json.loads(get_build_test_report(job_name="my-job", build_number=42))
    assert result["passCount"] == 99


def test_get_build_stages(mock_client):
    mock_client.get_build_stages.return_value = {
        "stages": [
            {"name": "Build", "status": "SUCCESS", "durationMillis": 5000},
            {"name": "Test", "status": "FAILED", "durationMillis": 3000},
        ]
    }
    result = json.loads(get_build_stages(job_name="my-job", build_number=42))
    assert len(result["stages"]) == 2


def test_stop_build(mock_client):
    result = json.loads(stop_build(job_name="my-job", build_number=42))
    assert result["result"] is True
    mock_client.stop_build.assert_called_once_with("my-job", 42)


def test_delete_build(mock_client):
    result = json.loads(delete_build(job_name="my-job", build_number=42))
    assert result["result"] is True
    mock_client.delete_build.assert_called_once_with("my-job", 42)


def test_get_build_artifact(mock_client):
    mock_response = MagicMock()
    mock_response.content = b'{"key": "value"}'
    mock_response.text = '{"key": "value"}'
    mock_client.jenkins_request.return_value = mock_response

    result = get_build_artifact(
        job_name="my-job", build_number=42, artifact_path="output.json"
    )
    assert '"key"' in result


def test_get_build_artifact_binary(mock_client):
    mock_response = MagicMock()
    mock_response.content = b"\x89PNG\r\n\x1a\n"
    mock_response.content.decode = MagicMock(side_effect=UnicodeDecodeError("utf-8", b"", 0, 1, ""))
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(
        get_build_artifact(
            job_name="my-job", build_number=42, artifact_path="image.png"
        )
    )
    assert result["encoding"] == "base64"
    assert "content" in result


def test_get_running_builds(mock_client):
    mock_client.get_running_builds.return_value = [
        {"name": "job1", "number": 10, "node": "master", "url": "http://j/job/job1/10/"},
        {"name": "job2", "number": 5, "node": "agent1", "url": "http://j/job/job2/5/"},
    ]
    result = json.loads(get_running_builds())
    assert len(result["items"]) == 2


def test_get_running_builds_pagination(mock_client):
    mock_client.get_running_builds.return_value = [
        {"name": f"job{i}", "number": i} for i in range(10)
    ]
    result = json.loads(get_running_builds(offset=2, limit=3))
    assert len(result["items"]) == 3
    assert result["offset"] == 2
    assert result["has_more"] is True
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
pytest tests/test_tools_builds.py -v
```

Expected: FAIL with `ImportError`.

- [ ] **Step 3: Write implementation**

`src/mcp_jenkins_client/tools/builds.py`:
```python
import base64
import json

import requests as req_lib

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request, build_job_url_path


@mcp.tool()
def list_builds(
    job_name: str,
    offset: int = 0,
    limit: int = 50,
) -> str:
    """List builds for a Jenkins job with server-side pagination."""
    path = build_job_url_path(job_name)
    return json.dumps(
        paginated_request(
            path=path,
            list_field="builds",
            tree_fields="number,url,result,timestamp,duration,displayName",
            offset=offset,
            limit=limit,
        )
    )


@mcp.tool()
def build_job(job_name: str, parameters: dict | None = None) -> str:
    """Trigger a build for a Jenkins job. Returns the queue item ID for tracking."""
    client = get_jenkins_client()
    queue_id = client.build_job(job_name, parameters=parameters)
    return json.dumps({"queue_id": queue_id})


@mcp.tool()
def get_build_info(job_name: str, build_number: int) -> str:
    """Get full details for a specific build including result, duration, and parameters."""
    client = get_jenkins_client()
    return json.dumps(client.get_build_info(job_name, build_number))


@mcp.tool()
def get_build_console_output(
    job_name: str,
    build_number: int,
    offset: int = 0,
    limit: int = 10000,
) -> str:
    """Get console log output for a build with byte-based pagination. Use offset/limit to read chunks."""
    client = get_jenkins_client()
    base_url = client.server.rstrip("/")
    job_path = build_job_url_path(job_name)
    url = f"{base_url}/{job_path}/{build_number}/logText/progressiveText"
    req = req_lib.Request("POST", url, params={"start": offset})
    response = client.jenkins_request(req.prepare())

    text = response.text
    total_size = int(response.headers.get("X-Text-Size", len(text)))
    more_data = response.headers.get("X-More-Data", "false") == "true"

    truncated = False
    if len(text) > limit:
        text = text[:limit]
        truncated = True

    return json.dumps({
        "output": text,
        "offset": offset,
        "next_offset": offset + len(text),
        "total_size": total_size,
        "has_more": more_data or truncated,
    })


@mcp.tool()
def get_build_env_vars(job_name: str, build_number: int) -> str:
    """Get environment variables used in a specific build."""
    client = get_jenkins_client()
    return json.dumps(client.get_build_env_vars(job_name, build_number))


@mcp.tool()
def get_build_test_report(job_name: str, build_number: int) -> str:
    """Get test results for a specific build including pass/fail/skip counts."""
    client = get_jenkins_client()
    return json.dumps(client.get_build_test_report(job_name, build_number))


@mcp.tool()
def get_build_stages(job_name: str, build_number: int) -> str:
    """Get pipeline stage information for a build (requires Pipeline job)."""
    client = get_jenkins_client()
    return json.dumps(client.get_build_stages(job_name, build_number))


@mcp.tool()
def stop_build(job_name: str, build_number: int) -> str:
    """Stop a currently running build."""
    client = get_jenkins_client()
    client.stop_build(job_name, build_number)
    return json.dumps({"result": True})


@mcp.tool()
def delete_build(job_name: str, build_number: int) -> str:
    """Permanently delete a build from the build history."""
    client = get_jenkins_client()
    client.delete_build(job_name, build_number)
    return json.dumps({"result": True})


@mcp.tool()
def get_build_artifact(job_name: str, build_number: int, artifact_path: str) -> str:
    """Download a build artifact by its relative path. Returns text content directly, or base64-encoded content for binary files."""
    client = get_jenkins_client()
    base_url = client.server.rstrip("/")
    job_path = build_job_url_path(job_name)
    url = f"{base_url}/{job_path}/{build_number}/artifact/{artifact_path}"
    req = req_lib.Request("GET", url)
    response = client.jenkins_request(req.prepare())
    try:
        response.content.decode("utf-8")
        return response.text
    except UnicodeDecodeError:
        return json.dumps({
            "encoding": "base64",
            "content": base64.b64encode(response.content).decode("ascii"),
        })


@mcp.tool()
def get_running_builds(offset: int = 0, limit: int = 50) -> str:
    """List all currently running builds across all nodes with pagination."""
    client = get_jenkins_client()
    all_builds = client.get_running_builds()
    page = all_builds[offset : offset + limit]
    return json.dumps({
        "items": page,
        "offset": offset,
        "limit": limit,
        "has_more": offset + limit < len(all_builds),
    })
```

- [ ] **Step 4: Update tools __init__.py**

`src/mcp_jenkins_client/tools/__init__.py`:
```python
from mcp_jenkins_client.tools import system  # noqa: F401
from mcp_jenkins_client.tools import jobs  # noqa: F401
from mcp_jenkins_client.tools import builds  # noqa: F401
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_tools_builds.py -v
```

Expected: 15 PASSED.

- [ ] **Step 6: Commit**

```bash
git add src/mcp_jenkins_client/tools/builds.py src/mcp_jenkins_client/tools/__init__.py tests/test_tools_builds.py
git commit -m "feat: builds tools - list, trigger, console output, artifacts, stages"
```

---

### Task 8: Nodes Tools (6 tools)

**Files:**
- Create: `src/mcp_jenkins_client/tools/nodes.py`
- Create: `tests/test_tools_nodes.py`
- Modify: `src/mcp_jenkins_client/tools/__init__.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_tools_nodes.py`:
```python
import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.nodes import (
    list_nodes,
    get_node_info,
    get_node_config,
    delete_node,
    enable_node,
    disable_node,
)


def test_list_nodes(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "computer": [
            {"displayName": "Built-In Node", "offline": False},
            {"displayName": "agent1", "offline": True},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(list_nodes())
    assert len(result["items"]) == 2
    assert result["items"][0]["displayName"] == "Built-In Node"


def test_get_node_info(mock_client):
    mock_client.get_node_info.return_value = {
        "displayName": "agent1",
        "offline": False,
        "numExecutors": 4,
    }
    result = json.loads(get_node_info(node_name="agent1"))
    assert result["displayName"] == "agent1"
    mock_client.get_node_info.assert_called_once_with("agent1")


def test_get_node_config(mock_client):
    mock_client.get_node_config.return_value = "<slave><name>agent1</name></slave>"
    result = get_node_config(node_name="agent1")
    assert "<slave>" in result
    mock_client.get_node_config.assert_called_once_with("agent1")


def test_delete_node(mock_client):
    result = json.loads(delete_node(node_name="agent1"))
    assert result["result"] is True
    mock_client.delete_node.assert_called_once_with("agent1")


def test_enable_node(mock_client):
    result = json.loads(enable_node(node_name="agent1"))
    assert result["result"] is True
    mock_client.enable_node.assert_called_once_with("agent1")


def test_disable_node(mock_client):
    result = json.loads(disable_node(node_name="agent1"))
    assert result["result"] is True
    mock_client.disable_node.assert_called_once_with("agent1", msg="")


def test_disable_node_with_message(mock_client):
    result = json.loads(disable_node(node_name="agent1", message="maintenance"))
    assert result["result"] is True
    mock_client.disable_node.assert_called_once_with("agent1", msg="maintenance")
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
pytest tests/test_tools_nodes.py -v
```

Expected: FAIL with `ImportError`.

- [ ] **Step 3: Write implementation**

`src/mcp_jenkins_client/tools/nodes.py`:
```python
import json

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request


@mcp.tool()
def list_nodes(offset: int = 0, limit: int = 50) -> str:
    """List all Jenkins agent nodes with server-side pagination."""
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
```

- [ ] **Step 4: Update tools __init__.py**

`src/mcp_jenkins_client/tools/__init__.py`:
```python
from mcp_jenkins_client.tools import system  # noqa: F401
from mcp_jenkins_client.tools import jobs  # noqa: F401
from mcp_jenkins_client.tools import builds  # noqa: F401
from mcp_jenkins_client.tools import nodes  # noqa: F401
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_tools_nodes.py -v
```

Expected: 7 PASSED.

- [ ] **Step 6: Commit**

```bash
git add src/mcp_jenkins_client/tools/nodes.py src/mcp_jenkins_client/tools/__init__.py tests/test_tools_nodes.py
git commit -m "feat: nodes tools - list, info, config, delete, enable/disable"
```

---

### Task 9: Views Tools (6 tools)

**Files:**
- Create: `src/mcp_jenkins_client/tools/views.py`
- Create: `tests/test_tools_views.py`
- Modify: `src/mcp_jenkins_client/tools/__init__.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_tools_views.py`:
```python
import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.views import (
    list_views,
    get_view_config,
    create_view,
    reconfig_view,
    delete_view,
    view_exists,
)


def test_list_views(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "views": [
            {"name": "All", "url": "http://j/view/All/"},
            {"name": "My View", "url": "http://j/view/My%20View/"},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(list_views())
    assert len(result["items"]) == 2
    assert result["items"][0]["name"] == "All"


def test_get_view_config(mock_client):
    mock_client.get_view_config.return_value = '<listView><name>My View</name></listView>'
    result = get_view_config(view_name="My View")
    assert "<listView>" in result
    mock_client.get_view_config.assert_called_once_with("My View")


def test_create_view(mock_client):
    config = '<listView><name>New View</name></listView>'
    result = json.loads(create_view(view_name="New View", config_xml=config))
    assert result["result"] is True
    mock_client.create_view.assert_called_once_with("New View", config)


def test_reconfig_view(mock_client):
    config = '<listView><name>My View</name><description>Updated</description></listView>'
    result = json.loads(reconfig_view(view_name="My View", config_xml=config))
    assert result["result"] is True
    mock_client.reconfig_view.assert_called_once_with("My View", config)


def test_delete_view(mock_client):
    result = json.loads(delete_view(view_name="My View"))
    assert result["result"] is True
    mock_client.delete_view.assert_called_once_with("My View")


def test_view_exists_true(mock_client):
    mock_client.view_exists.return_value = True
    result = json.loads(view_exists(view_name="My View"))
    assert result["exists"] is True


def test_view_exists_false(mock_client):
    mock_client.view_exists.return_value = False
    result = json.loads(view_exists(view_name="Nope"))
    assert result["exists"] is False
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
pytest tests/test_tools_views.py -v
```

Expected: FAIL with `ImportError`.

- [ ] **Step 3: Write implementation**

`src/mcp_jenkins_client/tools/views.py`:
```python
import json

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request


@mcp.tool()
def list_views(offset: int = 0, limit: int = 50) -> str:
    """List all Jenkins views with server-side pagination."""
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
```

- [ ] **Step 4: Update tools __init__.py**

`src/mcp_jenkins_client/tools/__init__.py`:
```python
from mcp_jenkins_client.tools import system  # noqa: F401
from mcp_jenkins_client.tools import jobs  # noqa: F401
from mcp_jenkins_client.tools import builds  # noqa: F401
from mcp_jenkins_client.tools import nodes  # noqa: F401
from mcp_jenkins_client.tools import views  # noqa: F401
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_tools_views.py -v
```

Expected: 7 PASSED.

- [ ] **Step 6: Commit**

```bash
git add src/mcp_jenkins_client/tools/views.py src/mcp_jenkins_client/tools/__init__.py tests/test_tools_views.py
git commit -m "feat: views tools - list, CRUD, exists"
```

---

### Task 10: Queue Tools (3 tools)

**Files:**
- Create: `src/mcp_jenkins_client/tools/queue.py`
- Create: `tests/test_tools_queue.py`
- Modify: `src/mcp_jenkins_client/tools/__init__.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_tools_queue.py`:
```python
import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.queue import (
    get_queue_info,
    get_queue_item,
    cancel_queue_item,
)


def test_get_queue_info(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "items": [
            {"id": 100, "task": {"name": "job1"}, "why": "Waiting for executor"},
            {"id": 101, "task": {"name": "job2"}, "why": "In quiet period"},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(get_queue_info())
    assert len(result["items"]) == 2
    assert result["items"][0]["id"] == 100


def test_get_queue_info_pagination(mock_client):
    mock_response = MagicMock()
    items = [{"id": i, "task": {"name": f"job{i}"}} for i in range(10)]
    mock_response.text = json.dumps({"items": items})
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(get_queue_info(offset=0, limit=10))
    assert result["has_more"] is True


def test_get_queue_item(mock_client):
    mock_client.get_queue_item.return_value = {
        "id": 100,
        "task": {"name": "my-job"},
        "why": "Waiting for executor",
        "blocked": True,
    }
    result = json.loads(get_queue_item(queue_id=100))
    assert result["id"] == 100
    mock_client.get_queue_item.assert_called_once_with(100)


def test_cancel_queue_item(mock_client):
    result = json.loads(cancel_queue_item(queue_id=100))
    assert result["result"] is True
    mock_client.cancel_queue.assert_called_once_with(100)
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
pytest tests/test_tools_queue.py -v
```

Expected: FAIL with `ImportError`.

- [ ] **Step 3: Write implementation**

`src/mcp_jenkins_client/tools/queue.py`:
```python
import json

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request


@mcp.tool()
def get_queue_info(offset: int = 0, limit: int = 50) -> str:
    """List all queued items waiting to be built, with server-side pagination."""
    return json.dumps(
        paginated_request(
            path="queue",
            list_field="items",
            tree_fields="id,task[name,url],why,blocked,buildable,stuck",
            offset=offset,
            limit=limit,
        )
    )


@mcp.tool()
def get_queue_item(queue_id: int) -> str:
    """Get full details for a specific queued item by its queue ID."""
    client = get_jenkins_client()
    return json.dumps(client.get_queue_item(queue_id))


@mcp.tool()
def cancel_queue_item(queue_id: int) -> str:
    """Cancel a queued build by its queue ID."""
    client = get_jenkins_client()
    client.cancel_queue(queue_id)
    return json.dumps({"result": True})
```

- [ ] **Step 4: Update tools __init__.py**

`src/mcp_jenkins_client/tools/__init__.py`:
```python
from mcp_jenkins_client.tools import system  # noqa: F401
from mcp_jenkins_client.tools import jobs  # noqa: F401
from mcp_jenkins_client.tools import builds  # noqa: F401
from mcp_jenkins_client.tools import nodes  # noqa: F401
from mcp_jenkins_client.tools import views  # noqa: F401
from mcp_jenkins_client.tools import queue  # noqa: F401
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_tools_queue.py -v
```

Expected: 4 PASSED.

- [ ] **Step 6: Commit**

```bash
git add src/mcp_jenkins_client/tools/queue.py src/mcp_jenkins_client/tools/__init__.py tests/test_tools_queue.py
git commit -m "feat: queue tools - list, item detail, cancel"
```

---

### Task 11: Plugins Tools (2 tools)

**Files:**
- Create: `src/mcp_jenkins_client/tools/plugins.py`
- Create: `tests/test_tools_plugins.py`
- Modify: `src/mcp_jenkins_client/tools/__init__.py`

- [ ] **Step 1: Write the failing tests**

`tests/test_tools_plugins.py`:
```python
import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.plugins import list_plugins, get_plugin_info


def test_list_plugins(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "plugins": [
            {"shortName": "git", "version": "5.0.0", "active": True},
            {"shortName": "pipeline", "version": "2.6", "active": True},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(list_plugins())
    assert len(result["items"]) == 2
    assert result["items"][0]["shortName"] == "git"


def test_list_plugins_pagination(mock_client):
    mock_response = MagicMock()
    plugins = [{"shortName": f"plugin{i}"} for i in range(10)]
    mock_response.text = json.dumps({"plugins": plugins})
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(list_plugins(offset=0, limit=10))
    assert result["has_more"] is True


def test_get_plugin_info(mock_client):
    mock_client.get_plugin_info.return_value = {
        "shortName": "git",
        "longName": "Git plugin",
        "version": "5.0.0",
        "active": True,
        "enabled": True,
    }
    result = json.loads(get_plugin_info(plugin_name="git"))
    assert result["shortName"] == "git"
    assert result["version"] == "5.0.0"
    mock_client.get_plugin_info.assert_called_once_with("git")
```

- [ ] **Step 2: Run tests to verify they fail**

```bash
pytest tests/test_tools_plugins.py -v
```

Expected: FAIL with `ImportError`.

- [ ] **Step 3: Write implementation**

`src/mcp_jenkins_client/tools/plugins.py`:
```python
import json

from mcp_jenkins_client.server import mcp, get_jenkins_client
from mcp_jenkins_client.pagination import paginated_request


@mcp.tool()
def list_plugins(offset: int = 0, limit: int = 50) -> str:
    """List all installed Jenkins plugins with server-side pagination."""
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
```

- [ ] **Step 4: Update tools __init__.py to final state**

`src/mcp_jenkins_client/tools/__init__.py`:
```python
from mcp_jenkins_client.tools import system  # noqa: F401
from mcp_jenkins_client.tools import jobs  # noqa: F401
from mcp_jenkins_client.tools import builds  # noqa: F401
from mcp_jenkins_client.tools import nodes  # noqa: F401
from mcp_jenkins_client.tools import views  # noqa: F401
from mcp_jenkins_client.tools import queue  # noqa: F401
from mcp_jenkins_client.tools import plugins  # noqa: F401
```

- [ ] **Step 5: Run tests to verify they pass**

```bash
pytest tests/test_tools_plugins.py -v
```

Expected: 3 PASSED.

- [ ] **Step 6: Commit**

```bash
git add src/mcp_jenkins_client/tools/plugins.py src/mcp_jenkins_client/tools/__init__.py tests/test_tools_plugins.py
git commit -m "feat: plugins tools - list and info"
```

---

### Task 12: Full Test Suite + Integration Verification

**Files:**
- No new files — verify everything works together

- [ ] **Step 1: Run the full test suite**

```bash
pytest tests/ -v
```

Expected: All tests PASSED (approximately 70+ tests across all modules).

- [ ] **Step 2: Verify tool count**

```bash
python -c "
import mcp_jenkins_client.tools  # noqa: F401
from mcp_jenkins_client.server import mcp
tools = mcp._tool_manager._tools if hasattr(mcp, '_tool_manager') else {}
print(f'Total tools registered: {len(tools)}')
for name in sorted(tools.keys()):
    print(f'  - {name}')
"
```

Expected: 47 tools listed.

- [ ] **Step 3: Verify entry point works**

```bash
python -c "from mcp_jenkins_client.server import main; print('Entry point OK')"
```

Expected: `Entry point OK`

- [ ] **Step 4: Commit if any fixes were needed**

```bash
git add -A && git commit -m "fix: integration verification fixes" || echo "Nothing to commit"
```

---

### Task 13: Dockerfile

**Files:**
- Create: `Dockerfile`

- [ ] **Step 1: Create Dockerfile**

`Dockerfile`:
```dockerfile
FROM python:3.12-slim AS builder

WORKDIR /app
COPY pyproject.toml .
COPY src/ src/
RUN pip install --no-cache-dir .

FROM python:3.12-slim

WORKDIR /app
COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin/mcp-jenkins-client /usr/local/bin/mcp-jenkins-client

ENTRYPOINT ["mcp-jenkins-client"]
```

- [ ] **Step 2: Verify Docker build**

```bash
docker build -t mcp-jenkins-client .
```

Expected: Build completes successfully.

- [ ] **Step 3: Commit**

```bash
git add Dockerfile
git commit -m "feat: add Dockerfile for container distribution"
```

---

### Task 14: README

**Files:**
- Create: `README.md`

- [ ] **Step 1: Create README.md**

`README.md`:
```markdown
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

## Configuration

Set the following environment variables:

| Variable | Required | Description |
|----------|----------|-------------|
| `JENKINS_URL` | Yes | Jenkins server URL |
| `JENKINS_USERNAME` | Yes | Jenkins username |
| `JENKINS_API_TOKEN` | Yes | Jenkins API token |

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

### Docker

```bash
docker run -e JENKINS_URL=https://jenkins.example.com \
           -e JENKINS_USERNAME=your-username \
           -e JENKINS_API_TOKEN=your-api-token \
           mcp-jenkins-client
```

## Available Tools (47)

### Jobs (13 tools)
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

### Builds (11 tools)
- `list_builds` — List builds for a job with pagination
- `build_job` — Trigger a build
- `get_build_info` — Get build details
- `get_build_console_output` — Get console log (paginated by bytes)
- `get_build_env_vars` — Get build environment variables
- `get_build_test_report` — Get test results
- `get_build_stages` — Get pipeline stage info
- `stop_build` — Stop a running build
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

### Queue (3 tools)
- `get_queue_info` — List queued items with pagination
- `get_queue_item` — Get queued item details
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

## Pagination

List tools support server-side pagination with `offset` and `limit` parameters:

```
Use list_jobs with offset=0, limit=10 to get the first 10 jobs
```

Console output supports byte-based pagination:

```
Use get_build_console_output with offset=0, limit=5000 to read the first 5KB
```

## License

MIT
```

- [ ] **Step 2: Run final full test suite**

```bash
pytest tests/ -v
```

Expected: All tests PASSED.

- [ ] **Step 3: Commit**

```bash
git add README.md
git commit -m "docs: add README with installation, config, and tool reference"
```

- [ ] **Step 4: Final verification**

```bash
pip install -e . && python -c "from mcp_jenkins_client.server import main; print('Ready to ship')"
```
