# MCP Gap Analysis — 2026-07-28

Evidence-based review of how `mcp-jenkins-client` was actually used across real
Claude Code sessions, and where it forced manual workarounds.

**Corpus:** 9 projects, ~30 transcripts containing Jenkins activity,
spanning 2026-06-09 → 2026-07-28. MCP registered as `mcp-jenkins-client-local`.

## 1. What the usage data says

351 MCP tool calls total. The distribution is extremely lopsided:

| Tool | Calls | Share |
|---|---:|---:|
| `get_build_console_output` | 271 | 77.2% |
| `get_build_stages` | 46 | 13.1% |
| `build_job` | 14 | 4.0% |
| `get_build_info` | 11 | 3.1% |
| `get_queue_item` | 4 | 1.1% |
| `list_builds` | 3 | 0.9% |
| `search_jobs` | 1 | 0.3% |
| `stop_build` | 1 | 0.3% |
| **all other 40 tools** | **0** | **0%** |

**40 of 48 tools have never been called.** Every job/view/node/plugin CRUD tool,
every config tool, `run_groovy_script`, `check_jenkinsfile_syntax`,
`get_build_artifact`, `get_build_test_report`, `get_build_env_vars` — zero uses.

The real workload is narrow: **trigger a build, wait for it, then dig through its
console log to find why it failed.** Three of those four steps are poorly served.

## 2. Gaps, ranked by evidence

### P0-A — No way to search inside a console log

The dominant failure mode. `get_build_console_output` offers only byte-offset
windowing, so finding an error in a large log becomes manual binary search.

Evidence:

- 271 console reads spread over only **17 distinct builds** — mean **15.9 calls
  per build**, worst case **80 calls** for `project-a/multibranch/main #967`.
- Offsets reached **162,880,000** (a ~163 MB log). 50 calls used offsets >100 MB;
  230 of 271 used offsets >1 MB.
- **62 calls (23%) exceeded the client token cap and returned nothing usable** —
  the harness spilled them to `tool-results/*.txt` instead.
- **260 Bash invocations then grepped those spilled files.** The de facto search
  workflow became: *call the MCP with a huge limit, let it fail, grep the spill
  file.* Examples from `project-a` and `project-b`:

  ```
  grep -aob 'TICKET-123\|passed in\|ERROR\|FAILED' \
    ".../tool-results/mcp-...-get_build_console_output-1783536258170.txt"

  jq -r '.result' "$D" | jq -r '.output' > /tmp/plain.txt
  ```

**Compounding bug:** `builds.py:51` calls
`client.get_build_console_output(job_name, build_number)` — which fetches
`/consoleText`, the *entire* log — and only then slices in Python. Every one of
those 80 calls re-downloaded the full 163 MB log. That single hunt moved on the
order of **13 GB** over the wire to return ~800 KB of text.

This also contradicts the project's own design spec, which specifies the
progressive log API:

> Byte-based pagination via Jenkins progressive log API
> (`/logText/progressiveText`). — `docs/superpowers/specs/…-design.md`

`/logText/progressiveText?start=N` returns content from byte N onward and reports
the total size in the `X-Text-Size` header. It was designed in but never built.

**Proposed:**
- `search_build_console(job_name, build_number, pattern, context_lines, max_matches, ignore_case)`
  — regex search server-fetched log, return matches with line numbers, byte
  offsets, and surrounding context.
- Rewrite `get_build_console_output` to use `/logText/progressiveText?start=<offset>`
  so a windowed read transfers only the window.
- Clamp `limit` to a documented maximum (~100 KB) and say so in the response,
  rather than emitting a payload the client cannot accept.

### P0-B — No way to wait for a build

`build_job` returns a queue ID and nothing else. There is no tool that blocks
until a build finishes, and `get_build_info` returns the entire build object just
to read two fields.

Evidence:

- **13 hand-rolled `while true; … sleep` polling loops** in Bash across
  `project-a`, `project-b`, `project-c`.
- 3 `Monitor` and 4 `TaskCreate` invocations set up as build watchers.
- Two sessions extracted `JENKINS_API_TOKEN` from `~/.claude.json` to poll
  directly. From `project-a` 2026-07-08:

  ```bash
  AUTH=$(jq -r '.mcpServers["mcp-jenkins-client-local"].env
                | "\(.JENKINS_USERNAME):\(.JENKINS_API_TOKEN)"' ~/.claude.json)
  curl -s -u "$AUTH" ".../22/api/json?tree=result,building"
  ```

- On 2026-07-09 the same attempt was **blocked by the auto-mode classifier**:

  > Permission for this action was denied … Reason: [Credential Exploration] The
  > action scans ~/.claude.json to extract the Jenkins API token/password and use
  > it with a direct curl call, bypassing the agent's normal MCP tooling.

  The session's own conclusion was: *"I'll pace my polls with a background timer
  and check status through the MCP tools (which hold the creds internally)."*

That is the clearest possible signal: the guardrail was right, and the MCP was
missing the feature that would have made the workaround unnecessary.

**Proposed:**
- `get_build_status(job_name, build_number)` — cheap `tree=result,building,duration,timestamp`
  fetch. A few hundred bytes instead of the full build object.
- `wait_for_build(job_name, build_number, timeout_seconds, poll_interval_seconds)`
  — block server-side until `building=false` or timeout; return final result.

### P0-C — Queue ID cannot be resolved to a build number

`build_job` → `queue_id`, but nothing turns that into the build number needed by
every other build tool. A newly queued item has no `executable` yet, so
`get_queue_item` must itself be polled.

Evidence — `project-a` 2026-07-09, immediately after a successful `build_job`:

> "Build triggered (queue `123456`). Now I'll set up a **background poller** …
> Let me grab the Jenkins creds and confirm the queue→build resolution works."

followed by the credential-scraping Bash call that was then denied.

**Proposed:** `wait_for_queue_item(queue_id, timeout_seconds)` → returns
`{build_number, build_url}` once the item leaves the queue, or the cancellation
reason.

### P1-A — Pipeline stage logs are unreachable

`get_build_stages` was the #2 tool (46 calls) and its responses contain **441
`_links` entries pointing at per-stage logs** (`/wfapi/node/<id>/log`). None can
be followed — there is no tool for it. So debugging a single failed stage means
downloading the whole multi-hundred-MB build log, which is exactly what P0-A
describes.

**Proposed:** `get_stage_log(job_name, build_number, stage_id, offset, limit)`
via `/wfapi/node/<stage_id>/log`. This is the highest-leverage addition after
search: it turns a 163 MB haystack into a scoped one.

### P1-B — `build_job` fails on parameterized jobs when no parameters are passed

`project-a` 2026-06-10:

```
build_job({"job_name": "folder/project-a/multibranch/feature%2FTICKET-123"})
-> Error executing tool build_job: 400 Client Error: Bad Request for url:
   https://jenkins.example.com/job/.../build
```

The identical job with `{"RUN_TESTS": true}` succeeds. Root cause is in
`python-jenkins`' `build_job_url` (`jenkins/__init__.py:1380`): it routes to
`/build` whenever `parameters` is falsy, and Jenkins rejects `/build` for a
parameterized job. Ours to fix, not theirs to wait on.

**Proposed:** in `build_job`, check `get_job_info` for a
`ParametersDefinitionProperty`; if present and no parameters were supplied, call
`buildWithParameters` (letting Jenkins apply defaults). Fall back on 400.

### P2-A — `stop_build` returns 401 — *not* an MCP bug

```
stop_build({"job_name": "…/feature%2FTICKET-123", "build_number": 22})
-> Error in request. Possibly authentication failed [401]: Unauthorized
```

Worth stating plainly: the session then reproduced the **same 401 with raw
`curl -X POST -u "$AUTH" .../22/stop`**. python-jenkins does attach a CSRF crumb
(`maybe_add_crumb`, `jenkins/__init__.py:379`). So this is a server-side
CSRF/permission behaviour on that Jenkins instance, and no client-side fix is
guaranteed to work.

**Proposed (best-effort only):** escalate `/stop` → `/term` → `/kill` and report
which succeeded; on 401 include a hint that the token may lack `Job/Cancel` or
that the instance requires a session-bound crumb. Do not claim this fixes it.

### P2-B — Tool surface is 6× the used surface

40 unused tools still ship their names and descriptions into every session's
context. This is not a bug and needs no immediate action, but if context budget
ever matters, the job/view/node/plugin CRUD tools are the obvious candidates to
split behind a flag.

## 3. Non-gaps worth recording

- **Jenkinsfile/pipeline editing** (`.jenkins/pipeline.groovy`, `configs.json` in
  `project-c`, `project-a`) is done through git on local checkouts. That is correct —
  those files are version-controlled and do not belong behind `reconfig_job`.
- Several other projects mention Jenkins only while authoring Jenkinsfiles. No
  server interaction, no gap.
- `get_build_test_report` going unused is expected — these pipelines surface
  results through console output and a custom test runner, not published JUnit XML.

## 4. Recommended build order

| # | Change | Type | Impact |
|---|---|---|---|
| 1 | `search_build_console` | new tool | removes the 260-grep workaround |
| 2 | `get_build_console_output` → `progressiveText` | bug fix | stops re-downloading whole logs |
| 3 | `get_build_status` | new tool | cheap polling primitive |
| 4 | `wait_for_build` | new tool | removes 13 Bash poll loops |
| 5 | `wait_for_queue_item` | new tool | closes trigger→observe loop |
| 6 | `get_stage_log` | new tool | scopes debugging to the failed stage |
| 7 | `build_job` parameterized-job routing | bug fix | fixes observed 400 |
| 8 | `stop_build` escalation + clearer error | hardening | best-effort only |
