# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

`mcp-jenkins-client` — an MCP server exposing Jenkins CI/CD operations as tools for AI assistants. Built on [python-jenkins](https://python-jenkins.readthedocs.io/) and FastMCP (from the `mcp` SDK). 54 tools across 7 modules.

Real-world usage is overwhelmingly one workflow: **trigger a build → wait for it → find out why it failed.** `docs/gap-analysis-2026-07-28.md` quantifies this from session transcripts (77% of all calls were console-log reads in July 2026). A November 2026 sample of 612 calls, after the log tools shipped, shows the same loop: `search_build_console` 42%, `build_job` 12%, the two wait tools 15%, raw console reads down to 4%. Optimize for that path; the CRUD tools are cold.

## Commands

A `.venv/` is already present in the repo root.

```bash
.venv/bin/python -m pytest                              # all tests (146)
.venv/bin/python -m pytest tests/test_tools_jobs.py     # one file
.venv/bin/python -m pytest -k test_search_jobs_regex    # one test
.venv/bin/pip install -e ".[dev]"                       # editable install + pytest
.venv/bin/mcp-jenkins-client                            # run the server (stdio)
docker build -t mcp-jenkins-client .

.venv/bin/python scripts/verify_live.py                 # live smoke test — lists jobs
.venv/bin/python scripts/verify_live.py --job "<path>" --build N
```

There is no linter or formatter configured.

The unit suite is entirely mock-based, so it cannot catch anything that depends
on a real server. `scripts/verify_live.py` covers that gap: it is read-only,
imports `src/` directly (so it needs no MCP session and no server restart), and
reads credentials from `.mcp.json` — which is gitignored and must stay that way.
Point it at a **failed Pipeline build**; that exercises the most fragile paths
(progressive-log tail, byte-offset round-trip, wfapi stage drill-down).

## Configuration

Three required env vars, read by `config.Settings` (pydantic-settings): `JENKINS_URL`, `JENKINS_USERNAME`, `JENKINS_API_TOKEN`. Optional `JENKINS_TIMEOUT` (seconds, default 60) is passed to `jenkins.Jenkins(timeout=...)` — python-jenkins applies it to every request, streamed or not; without it a stalled Jenkins hangs a call forever. They are only read on first tool call, not at startup — bad credentials surface as an error from the first tool invocation.

## Versioning

`version` in `pyproject.toml` is the only source of truth (SemVer, 0.x for now). `server.py` reads it from the installed package metadata and sets it as the MCP `serverInfo` version — FastMCP has no version setting and would otherwise report the mcp SDK's own version. To release: bump `version`, commit, `git tag vX.Y.Z`, push `main` and the tag. No changelog file; write release notes on the tag.

## Architecture

**Flat tool registry.** A single module-level `FastMCP` instance lives in `server.py`. Every tool is a standalone sync function in a `tools/*.py` module, registered with `@tool()` from `server.py` — **never `@mcp.tool()`**. FastMCP runs sync tools directly on its event loop, so one blocking call (a wait, a slow log stream) froze every other request; `tool()` registers an async wrapper that runs the function in a worker thread and returns the original function, so tests still call it directly. `tests/test_mcp_protocol.py` covers this through the real MCP protocol. `tools/__init__.py` imports every module purely for its registration side effects, and `server.main()` imports `mcp_jenkins_client.tools` before `mcp.run()` — a new tool module is invisible until it is added to `tools/__init__.py`.

**Client lifecycle.** `server.get_jenkins_client()` lazily builds and caches a global `jenkins.Jenkins`. Tools call it per invocation rather than holding a reference. `server.reset_client()` exists for tests; the `mock_client` fixture in `tests/conftest.py` monkeypatches `server_module._jenkins_client` directly, so tools under test transparently receive a `MagicMock`.

**Tests call tool functions directly** (importing them from their module) rather than going through MCP. Assertions check the JSON string returned and the underlying python-jenkins call.

### Pagination — three distinct patterns

Which one a tool uses matters, because two of them are not actually server-side.

1. **Server-side** via `pagination.paginated_request()`. Builds a Jenkins `tree` query with a range specifier (`jobs[name,url,color]{0,50}`) and sends it through `client.jenkins_request()` so python-jenkins handles auth/crumbs. Used by `list_jobs` (non-recursive), `list_nodes`, `list_views`, `get_queue_info`, `list_plugins`. `has_more` is inferred from `len(items) == limit` — there is no total count.
2. **Client-side over a full fetch**: `list_builds`, `get_running_builds`, `list_jobs(recursive=True)`, `search_jobs`. These pull everything first (`get_all_jobs()`, full job info) then slice. They return a real `total`/`total_matches`. Tool docstrings warn about cost on large instances — keep those warnings when editing.
3. **Byte-based** for `get_build_console_output` and `get_stage_log`, returning `next_offset` for the caller to chain. `limit` is clamped to `CONSOLE_MAX_BYTES` (100 KB) because larger results blow the MCP client's token cap and get dropped wholesale.

### Console log access

Logs on this workload reach 160 MB+, so the log path has its own rules:

- **Never fetch via `client.get_build_console_output()`** — that hits `/consoleText`, which returns the *entire* log regardless of the window you want. `pagination.fetch_console_chunk()` uses `/logText/progressiveText?start=N` instead, transferring only the tail from `N`, and reads the true total from the `X-Text-Size` header.
- **Two byte counts.** progressiveText sends every lone LF as CRLF, but its `start=` and `X-Text-Size` count bytes of Jenkins' *raw* log, so the text received is longer than the positions it is addressed by (one byte per Linux-agent line). Every offset a tool hands out (`byte_offset`, `offset`, `next_offset`) is a raw position, converted by `pagination.to_log_position()`. The conversion is exact when a log has one line-ending style (`offsets_exact: true`); when it mixes both, an original CRLF and an added one look alike, so it errs early: a hit lands on its line or up to `offset_slack` bytes before (bounded by the rarer style's line count — thousands of bytes for a Windows agent's CRLF output followed by `[Pipeline]` LF lines), pages overlap, never skip. The model assumes the body differs from the raw log only by those added CRs — checked live on an 84 MB log with Windows steps (no U+FFFD replacement characters; added bytes ≤ CRLF count). If Jenkins ever re-encoded invalid bytes, `added` would exceed the CRLF count and offsets could land late; that has not been observed, so there is no guard. A `start` past the end makes Jenkins restart from byte 0, so `get_build_console_output` returns nothing for it. Mixing the two counts is what broke search-to-window and paging (verified live: a mid-log hit landed 21,799 bytes late, pages skipped ~570 chars each).
- `pagination.iter_console_lines()` streams via `iter_content` and splits on raw bytes, yielding received-text positions plus how many CRLF line ends came before; callers convert once the stream ends and the totals are known. Don't switch it to `iter_lines()` — that strips the terminator and loses the count.
- `search_build_console` is the intended entry point for "why did this fail". It streams the log once and returns matches with line numbers and byte offsets; those offsets feed back into `get_build_console_output`.

### wfapi is a three-level tree

`get_build_stages` → `get_stage_log` → step logs. The trap: **a stage node's own `/wfapi/log` is usually empty** — Jenkins attaches output to the leaf step nodes. `_collect_stage_log()` therefore falls back to `/execution/node/<id>/wfapi/describe` and concatenates each `stageFlowNodes` entry's log. `get_build_stages` strips the `_links` blob by default (`include_links=True` restores it); the stage `id` is all the log tools need.

`get_failed_stage_log` is the one-call shortcut: first stage with status in `FAILED_STATUSES`, tail of its log.

### Blocking tools

`wait_for_build` and `wait_for_queue_item` block server-side, bounded by `timeout_seconds` (default 300, max 3600). On expiry they return the current state with `timed_out: true` rather than raising, so the caller re-invokes to keep waiting — that keeps each call inside MCP client request timeouts. While they wait they call `server.report_progress()` (as does `search_build_console`, every `PROGRESS_EVERY_LINES` lines), which relays MCP progress notifications from the worker thread so the client does not abort a silent call as idle; it is a no-op outside an MCP request. Claude Code still moves any call longer than ~2 min to the background — that is client policy and harmless, the result arrives as a notification. `get_build_status` is the cheap `tree=`-scoped poll primitive both are built on; prefer it over `get_build_info` when you only need result/building.

Recursive/search results are deliberately stripped to `name`/`url`/`color`/`fullname` — `get_all_jobs()` returns deeply nested structures that otherwise blow up the response.

### Jenkins HTTP quirks (learned the hard way)

- Pass an unprepared `requests.Request` to `client.jenkins_request()`, never a `PreparedRequest`. python-jenkins calls `.prepare()` itself and expects a `cookies` attribute; a manually built `PreparedRequest` breaks auth.
- Build URLs via `pagination.job_url()` / `pagination.build_url()`. They mirror python-jenkins' own `_get_job_folder` + `_get_encoded_params` encoding, so a multibranch job name that already contains `%2F` becomes `%252F` — which is what Jenkins actually expects. `pagination.build_job_url_path()` does the equivalent for folder paths in `list_jobs`.
- POST `/build` on a multibranch project starts a branch scan and answers 302 to the folder's HTML page. Behind an auth proxy that page can answer 401 with valid credentials, so `build_job` detects the project (`_class` in the same `tree=` request as the parameter check) and sends the POST with a response hook that drops `Location`, so `requests` never follows it. `stop_build`'s 401 below may be the same redirect — unverified.
- Recursive job listing always searches all folder depths; a `folder_depth` parameter was tried and removed.
- `python-jenkins`' `build_job_url` routes to `/build` whenever `parameters` is falsy, and Jenkins answers **400** for a parameterized job. `build_job` works around it by checking `get_job_info` for a `ParametersDefinitionProperty` and calling `buildWithParameters` (plus a 400 retry as backstop).
- `stop_build`'s 401 on some instances is **server-side** — it reproduces with raw `curl`, and python-jenkins does attach a CSRF crumb. The `/stop` → `/term` → `/kill` escalation is best-effort; don't claim it fixes the 401.

### Return conventions

Tools return `str`, never dicts. `dict`/`list` results are `json.dumps()`-ed; XML config and console text are returned raw; mutations return `{"result": true}`; `build_job` returns `{"queue_id": N}`; existence checks return `{"exists": bool}`. `get_build_artifact` returns text directly, falling back to `{"encoding": "base64", "content": ...}` on `UnicodeDecodeError`.

No custom exception wrapping, no retries, no caching — python-jenkins exceptions propagate to FastMCP, which turns them into MCP errors.

## Docs

- `docs/gap-analysis-2026-07-28.md` — evidence-based review of ~30 session transcripts: which tools are actually used (8 of 48 at the time), where the MCP was bypassed for raw `curl`, and the reasoning behind the log/wait tooling above. Read this before adding tools; it is the record of what the workload really is.
- `docs/superpowers/specs/2026-05-07-jenkins-mcp-server-design.md` — original design spec (tool inventory, pagination strategy, and an out-of-scope list: SSL config, multi-instance, Blue Ocean API, credential/promotion management, plugin installation, log streaming). Its "47 tools" count is stale. Note it specified `/logText/progressiveText` from the start — that was only implemented on 2026-07-28.
