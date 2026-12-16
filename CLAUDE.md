# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

`mcp-jenkins-client` — an MCP server exposing Jenkins CI/CD operations as tools for AI assistants. Built on [python-jenkins](https://python-jenkins.readthedocs.io/) and FastMCP (from the `mcp` SDK). 54 tools across 7 modules.

Real-world usage is overwhelmingly one workflow: **trigger a build → wait for it → find out why it failed.** `docs/gap-analysis-2026-07-28.md` quantifies this from session transcripts (77% of all calls were console-log reads in July 2026). A November 2026 sample of 612 calls, after the log tools shipped, shows the same loop: `search_build_console` 42%, `build_job` 12%, the two wait tools 15%, raw console reads down to 4%. Optimize for that path; the CRUD tools are cold.

## Commands

A `.venv/` is already present in the repo root.

```bash
.venv/bin/python -m pytest                              # all tests (338)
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
(one shared log download, the second search on the local copy, byte-offset
round-trip, wfapi stage drill-down). It uses a fresh temporary log cache.

## Configuration

Three required env vars, read by `config.Settings` (pydantic-settings): `JENKINS_URL`, `JENKINS_USERNAME`, `JENKINS_API_TOKEN`. Optional `JENKINS_TIMEOUT` (seconds, default 60) is passed to `jenkins.Jenkins(timeout=...)` — python-jenkins applies it to every request, streamed or not; without it a stalled Jenkins hangs a call forever. Optional `JENKINS_LOG_CACHE_MB` (default 1024) caps the log cache on disk; `0` turns it off. Optional `JENKINS_RETRIES` (default 3) sets the HTTP retry count; `0` disables retries. They are only read on first tool call, not at startup — bad credentials surface as an error from the first tool invocation.

## HTTP mode

`MCP_TRANSPORT=http` (read from the environment in `server.main`, so that stdio still starts without any setting) runs one server for many users: `http_mode.py`. The worst thing that can happen in it is a call with, or an answer for, another user. Its rules:

- **The caller comes from the headers of the HTTP request that carries the tool call**, read anew by `get_jenkins_client()` through FastMCP's request context. Never from the session, an HTTP middleware's context variable (FastMCP runs a session in the context of the request that opened it), the environment or an earlier call. No caller: an error, never another client.
- **One `jenkins.Jenkins` per caller** (`ClientStore`, keyed by a hash of the credentials): connections, cookies and crumbs live in it. Dropping one only forgets it.
- **A thread that a tool starts has no request.** Hand it the client, as `log_text._Download` gets it; `get_jenkins_client()` there raises. Running downloads are per client for that reason; only saved copies are shared, and every read asks Jenkins for the build as the caller first.
- **Sessions are tied to their caller by the SDK** (since 1.30): `OwnedSessions` sets `scope["user"]`. Without it two callers on one session with equal request ids can get each other's answers.
- **Nothing may hold up everybody.** Tools run in up to 200 threads. Patterns from the caller go through `patterns.Pattern`, never `re`: `re` holds the interpreter lock for a whole match. Anything that loads a whole answer needs a size limit: `LimitedAdapter` gives every non-streamed request of a caller's client one; a streamed one must bring its own (`read_at_most`).
- A cancelled call is answered over HTTP (the answer ends the request) and silent over stdio.

`tests/test_http_mode.py` runs the real server against a fake Jenkins over HTTP that records whose token each request carried. A new tool that keeps state or starts a thread needs a test there with two users.

## Versioning

`version` in `pyproject.toml` is the only source of truth (SemVer, 0.x for now). `server.py` reads it from the installed package metadata and sets it as the MCP `serverInfo` version — FastMCP has no version setting and would otherwise report the mcp SDK's own version. To release: bump `version`, run `uv lock` (`uv.lock` records the project's own version, and CI installs with `--locked`, so a stale lock fails the run), commit, `git tag -a vX.Y.Z`, push `main` and the tag (the pre-push hook checks both), then `gh release create vX.Y.Z --verify-tag --notes-file <notes>`. Publishing the release runs `.github/workflows/publish.yml`: tests on Python 3.10 and 3.14, checks the tag matches `version`, builds, uploads to PyPI through Trusted Publishing (no token; GitHub environment `pypi`), then attaches the same wheel and sdist to the release. A tag with no release publishes nothing; to publish an existing tag, run the workflow by hand with that tag. A PyPI version number can never be reused, even after deleting it. No changelog file; release notes go on the GitHub release and describe what changed since the previous release (v0.1.0's describe the whole package), in user-facing terms rather than implementation detail. PyPI shows the README of the newest release, so a README change reaches the PyPI page only with the next release. To check what clients actually run after a release, start the configured command (e.g. `uvx mcp-jenkins-client`) through an MCP client and read `serverInfo.version` from the initialize result.

## Architecture

**Flat tool registry.** A single module-level `FastMCP` instance lives in `server.py`. Every tool is a standalone sync function in a `tools/*.py` module, registered with `@tool()` from `server.py` — **never `@mcp.tool()`**. FastMCP runs sync tools directly on its event loop, so one blocking call (a wait, a slow log stream) froze every other request; `tool()` registers an async wrapper that runs the function in a worker thread and returns the original function, so tests still call it directly. `tests/test_mcp_protocol.py` covers this through the real MCP protocol. `tools/__init__.py` imports every module purely for its registration side effects, and `server.main()` imports `mcp_jenkins_client.tools` before `mcp.run()` — a new tool module is invisible until it is added to `tools/__init__.py`.

**Server instructions.** `server.INSTRUCTIONS` is sent to the client at initialize: a short guide to the trigger → wait → find-the-failure loop. Clients that defer tool schemas show only tool names until a tool is loaded, so the docstrings are unseen when the first tool is picked; the instructions are not. Backticks in it mark tool names only — `test_instructions_name_only_registered_tools` fails if one is not a registered tool, so rename it there when renaming a tool. This is why the project ships no Claude Code skill: the instructions reach every MCP client and live next to the code.

**Client lifecycle.** Over stdio, `server.get_jenkins_client()` lazily builds and caches a global `jenkins.Jenkins` (HTTP mode: see there). Tools call it per invocation rather than holding a reference. `server.reset_client()` exists for tests; the `mock_client` fixture in `tests/conftest.py` monkeypatches `server_module._jenkins_client` directly, so tools under test transparently receive a `MagicMock`.

**Tests call tool functions directly** (importing them from their module) rather than going through MCP. Assertions check the JSON string returned and the underlying python-jenkins call.

Protocol behavior (scheduling, progress, cancellation, initialize) is tested in `tests/test_mcp_protocol.py` through an in-memory client. Tests that need exact message timing, or must see every message the server sends, use its `_raw_session()`, which speaks JSON-RPC directly. A test for a crash must keep reading until the crashing step has run: the first early-cancel test passed on the broken code because it stopped at the ping's answer, before the late response that stopped the server.

### Pagination — three distinct patterns

Which one a tool uses matters, because two of them are not actually server-side.

1. **Server-side** via `pagination.paginated_request()`. Builds a Jenkins `tree` query with a range specifier (`jobs[name,url,color]{0,50}`) and sends it through `client.jenkins_request()` so python-jenkins handles auth/crumbs. Used by `list_jobs` (non-recursive), `list_nodes`, `list_views`, `get_queue_info`, `list_plugins`. `has_more` is inferred from `len(items) == limit` — there is no total count.
2. **Client-side over a full fetch**: `list_builds`, `get_running_builds`, `list_jobs(recursive=True)`, `search_jobs`. These pull everything first (`get_all_jobs()`, full job info) then slice. They return a real `total`/`total_matches`. Tool docstrings warn about cost on large instances — keep those warnings when editing.
3. **Byte-based** for `get_build_console_output` and `get_stage_log`, returning `next_offset` for the caller to chain. `limit` is clamped to `CONSOLE_MAX_BYTES` (100 KB) because larger results blow the MCP client's token cap and get dropped wholesale.

### Console log access

Logs on this workload reach 160 MB+, so the log path has its own rules:

- **Never fetch via `client.get_build_console_output()`** — that hits `/consoleText`, which returns the *entire* log regardless of the window you want. The log store reads `/logText/progressiveText?start=N`, which transfers only the text from `N`.
- **One rule for positions.** Every offset a tool hands out or takes (`byte_offset`, `offset`, `next_offset`, `from_offset`, `total_size`) is a byte position in the text this server returns: the text exactly as progressiveText sent it, counted from byte 0. Jenkins' raw-log positions (`start=`, `X-Text-Size`) differ — lone LF sent as CRLF, invalid bytes as U+FFFD, a non-UTF-8 build charset re-encoded — and stay inside the store. The old conversion between the two was wrong in principle and is gone (verified live: a mid-log hit landed 21,799 bytes late, pages skipped ~570 chars each).
- **The log store** (`log_text.py`; design: `docs/superpowers/specs/2026-11-29-log-reading-design.md`). `log_chunks(job, build, start)` is the one way tools read a log: a context manager yielding a `LogReader` over the text from `start`, with `.length` (known so far) and `.finished`. Each build has an exact local copy under `$XDG_CACHE_HOME/mcp-jenkins-client/logs/`, keyed by server, job, build number and build timestamp; the key request (`api/json?tree=timestamp`) also makes a deleted build fail instead of serving its copy. A finished copy costs only the key request. Otherwise one background download per build (per process and user) appends to a temp file that every reader follows, and is swapped in with `os.replace` when it ends; it stops early once no reader is left. `JENKINS_LOG_CACHE_MB` caps the disk; `0`, or any cache error (full disk, foreign-owned directory), turns the cache off for 10 minutes: reads stream from Jenkins with the same positions (a read caught mid-download fails once, asking for a retry).
- **Download only as far as needed, then resume.** The shared download stops when the last reader leaves and saves what arrived. A copy that ended at a response's end is `exact` (its raw size is that response's `X-Text-Size`); one cut mid-stream is an `estimate`, carrying a never-late `lower_bound()` on its raw end plus a margin. Resuming an estimate requests `progressiveText?start=bound−OVERLAP` (`OVERLAP` = 72 KB) and appends the new text after a unique match of the copy's tail (4 KB needle, then 64 KB); if that is not unique, or the response came from byte 0, it falls back to a checked download from 0 that skips `len(copy)` and verifies the seam — never rewriting text a reader is following. The lower bound counts code points minus added CRs over the whole current download, so it is never past the true position for any ASCII-compatible charset.
- `log_lines.iter_lines()` splits the chunks into `(line_number, offset, text)` in linear time; a line over `MAX_LINE_BYTES` comes out in pieces that share its line number.
- `search_build_console` (`log_search.search`) is the intended entry point for "why did this fail". It always reads from 0, so line numbers are absolute and context before `from_offset` is there, and stops once `max_matches` matches and their context are collected unless `count_all` — so `total_matches` is a lower bound unless `scanned_all` (and `truncated` is true whenever it stopped early). Passing `next_offset` back as `from_offset` returns every match once (a running build's unfinished last line may repeat); `byte_offset` feeds `get_build_console_output`. A pattern that is plain ASCII words or an alternation of them (`literal_words()`, e.g. `error|FAILED|traceback`) takes a substring fast path — `bytes.find` on a lowercased chunk — that returns a result identical to the per-line regex path; anything else goes through `patterns.Pattern`: the `regex` module, first for 20 ms holding the interpreter lock, then up to 5 s without it, at most 60 s of computing per call. Giving the lock up on every line instead made four searches at once 20 times slower. `regex` differs from `re` in `\w`/`\s` (Unicode rules) and knows POSIX classes; braces that mean fuzzy matching there (`foo{e}`) are escaped. The pattern is measured on the tree `re` parses (`re._parser`, private but unchanged from 3.10 to 3.14), because `regex` writes counted repeats out: a short pattern could fill the memory.

### Build-number aliases

`build_ref.py` lets callers name a build instead of guessing its number. `resolve_build_number(job, build_number)` accepts an `int`, a digit string, or one of `ALIASES` (`lastBuild`, `lastSuccessfulBuild`, `lastFailedBuild`, `lastCompletedBuild`); anything else raises `ValueError`. It is called as the **first line of each tool body** — not a decorator, because FastMCP reads tool signatures through `__wrapped__`. An alias costs one `GET <job>/<alias>/api/json?tree=number,timestamp` (404 → "job has no lastSuccessfulBuild"); the returned timestamp is passed to the log store so it skips its own key request. The 12 build tools take `int | str`; **`delete_build` stays `int`-only** (an alias could race a newly started build). When an alias was used, `with_build_number()` stamps the resolved `build_number` onto a JSON-object response — it guards `isinstance(result, dict)`, because python-jenkins returns `None` for some tools (env vars, test report, stages) and `None` is not an object to stamp. `wait_for_build`'s docstring warns that `lastBuild` right after `build_job` is the *previous* build; use `wait_for_queue_item`'s number.

### wfapi is a three-level tree

`get_build_stages` → `get_stage_log` → step logs. The trap: **a stage node's own `/wfapi/log` is usually empty** — Jenkins attaches output to the leaf step nodes. `_collect_stage_log()` therefore falls back to `/execution/node/<id>/wfapi/describe` and concatenates each `stageFlowNodes` entry's log. `get_build_stages` strips the `_links` blob by default (`include_links=True` restores it); the stage `id` is all the log tools need.

`get_failed_stage_log` is the one-call shortcut: first stage with status in `FAILED_STATUSES`, tail of its log.

### Blocking tools

`wait_for_build` and `wait_for_queue_item` block server-side, bounded by `timeout_seconds` (default 300, max 3600). On expiry they return the current state with `timed_out: true` rather than raising, so the caller re-invokes to keep waiting — that keeps each call inside MCP client request timeouts. While they wait they call `server.report_progress()` (as do `search_build_console`, with its scan offset every `PROGRESS_EVERY_LINES` lines, and the log store, with the downloaded bytes while a reader waits), which relays MCP progress notifications from the worker thread so the client does not abort a silent call as idle; it is a no-op outside an MCP request, and skips a value not larger than the last one sent for that call (MCP progress must increase). Claude Code still moves any call longer than ~2 min to the background — that is client policy and harmless, the result arrives as a notification. A cancelled call (`notifications/cancelled`) must go silent: some clients drop the connection on any response or progress for a request they cancelled. So `tool()` relays progress from a task inside the request's cancel scope, returns at once on cancel (`abandon_on_cancel=True`), and the worker's next `report_progress` raises `CallCancelled`; `server.py` also patches mcp 1.x's `RequestResponder.cancel` to send no response (`tests/test_mcp_protocol.py` covers all three). The patch drops a cancel that arrives before the handler has started, as mcp 1.x does: entering the responder replaces its cancel scope, so marking that request completed made its answer fail with "Request already responded to" and stopped the server. `get_build_status` is the cheap `tree=`-scoped poll primitive both are built on; prefer it over `get_build_info` when you only need result/building.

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

No custom exception wrapping — python-jenkins exceptions propagate to FastMCP, which turns them into MCP errors. Transient failures are retried at the HTTP layer (`server.TimeoutAwareRetry`, `JENKINS_RETRIES`, default 3): 502/503/504 responses on idempotent methods and refused connections (`NewConnectionError`). Never retried: read timeouts and connect timeouts (Jenkins may already be processing the request), and any non-idempotent method such as POST on a status error — a sent POST is never repeated. The only cache is the log store's copies of console logs; job lists, status and stage logs are always fetched.

## Publishing

This repo is open source (MIT). **`main` is the only publishable branch.** A separate local branch keeps the original pre-scrub history, which contains internal data from the Jenkins instance this was tested against; it must never be pushed. A local `pre-push` hook (in `.git/`, not tracked) enforces both: it blocks any push containing that private history, and any new commit whose message, added lines or file names match `.git/private-name-patterns` (employer-identifying names). So:

- Push only `main`; never `git push --all` / `--mirror`, and never the private-history branch. The hook is local to a clone and `--no-verify` skips it — before merging a branch into `main`, also search the whole branch (messages + diff) for those names.
- Anything derived from real sessions (docs, tests, examples) must use generic names: `jenkins.example.com`, `my-job` / `project-a`, `TICKET-123`, `your-username`. Never a real job path, hostname, ticket ID or user name. The one deliberate exception is the repository URL under `[project.urls]` in `pyproject.toml`, which the PyPI page links to; a commit that adds or changes that line is blocked by the hook and has to be pushed with `--no-verify` by the owner, after the manual name search. `.mcp.json` (credentials) and `.claude/settings.local.json` are gitignored and must stay that way.

## Docs

- `docs/gap-analysis-2026-07-28.md` — evidence-based review of ~30 session transcripts: which tools are actually used (8 of 48 at the time), where the MCP was bypassed for raw `curl`, and the reasoning behind the log/wait tooling above. Read this before adding tools; it is the record of what the workload really is.
- `docs/superpowers/specs/2026-11-29-log-reading-design.md` — design of the current log path: exact positions over a local copy of the text Jenkins sends, on-demand chunked download with overlap-matching resume, one shared download per build, the word fast path, aliases, retries. The reasoning behind every rule in "Console log access" above.
- `docs/superpowers/plans/2026-11-29-log-reading.md` — the task-by-task plan that built it (ten test-first tasks, each closed by a live check).
- `docs/superpowers/specs/2026-05-07-jenkins-mcp-server-design.md` — original design spec (tool inventory, pagination strategy, and an out-of-scope list: SSL config, multi-instance, Blue Ocean API, credential/promotion management, plugin installation, log streaming). Its "47 tools" count is stale. Note it specified `/logText/progressiveText` from the start — that was only implemented on 2026-07-28.
