# Log Reading Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serve `search_build_console` and `get_build_console_output` from a local
copy of the text Jenkins sends, downloaded in chunks on demand and shared by
parallel callers, with exact positions, a fast path for word searches,
build-number aliases, and retries.

**Architecture:** A new line splitter (`log_lines.py`), a log store
(`log_text.py`) that owns the on-disk copy, the shared download and resuming, and
a search engine (`log_search.py`); the two tools become thin wrappers. Raw Jenkins
positions are used only where Jenkins reports them; the raw-position conversion
layer in `pagination.py` is deleted. Aliases live in `build_ref.py`; retries and
pooling in `server.py`.

**Tech Stack:** Python ≥ 3.10, python-jenkins, requests/urllib3, FastMCP
(`mcp>=1.27.0,<2`), pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-11-29-log-reading-design.md`

## Global Constraints

- Every new `.py` file starts with the two SPDX lines used across the repo
  (`# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors`,
  `# SPDX-License-Identifier: MIT`).
- Tools stay sync functions registered with `@tool()` from `server.py`, never
  `@mcp.tool()`, and return `str` (`json.dumps` for objects).
- Nothing may print to stdout (the MCP channel). Cache diagnostics go to stderr.
- No new dependencies; stdlib only beyond what `pyproject.toml` already has.
- Settings and defaults: `JENKINS_LOG_CACHE_MB` = 1024 (`0` disables the cache),
  `JENKINS_RETRIES` = 3 (`0` disables), `JENKINS_TIMEOUT` unchanged (60).
- Cache directory: `$XDG_CACHE_HOME/mcp-jenkins-client/logs/`, default
  `~/.cache/mcp-jenkins-client/logs/`, mode `0700`.
- Retention: copies older than 7 days, temp files older than 1 hour.
- Resume constants: request from `bound − 72 KB`; needles of 4 KB, then 64 KB.
- `MAX_LINE_BYTES` = 64 × 1024; `CONSOLE_MAX_BYTES` = 100 000; `max_matches` 1–200;
  `context_lines` 0–20; `MAX_LINE_CHARS` = 2000; `SEARCH_CHAR_BUDGET` = 200 000.
- Retry policy: `backoff_factor=0.5`, `status_forcelist=(502, 503, 504)`,
  `respect_retry_after_header=False`, `raise_on_status=False`, `pool_maxsize=40`.
- Tests and docs use generic names only (`jenkins.example.com`, `my-job`,
  `project-a`); never data from a real Jenkins.
- Commit after each task; the repo's commit style is Conventional Commits with the
  `Co-Authored-By` trailer.

## Review Focus

1. **An empty log, or one without a trailing newline** — search returns no
   matches and `scanned_all: true`; a window returns `""` with `has_more: false`
   once finished. Test in Task 6.
2. **A build deleted between calls** (the key request returns 404) — a clear
   error, and the cached copy is not served. Test in Task 3.
3. **`from_offset` or `offset` past the end, negative, or mid-line** — negative
   clamps to 0; past the end of a finished log returns nothing; a mid-line
   `from_offset` makes the search start at the next line, while a mid-line window
   `offset` reads from exactly there. Test in Task 6.
4. **An invalid regex** — `re.error` is raised before any download starts (no
   request made). Test in Task 6.
5. **A single 10 MB line** (base64 blob) — split into pieces, every piece's offset
   exact, the returned `line` clipped to `MAX_LINE_CHARS`. Test in Task 6.

---

## Before you start

Work on a branch: `git checkout main && git checkout -b feat/log-reading`. After
Task 10 and the whole-branch review, merge it into `main`
(`git checkout main && git merge --no-ff feat/log-reading`), then merge `main`
into the local private-history branch, if you keep one, and switch back to
`main`. Push only `main`; never push the private-history branch.

## Build-order gates

The spec's build order has six steps, each its own commit series and each closed
by a **live gate**: run `.venv/bin/python -m pytest` (all pass) and
`.venv/bin/python scripts/verify_live.py --job "<failed Pipeline build path>"
--build <N>` over the owner's VPN, with the step's numbers below. If Jenkins is
unreachable, stop and ask the owner; do not skip a gate.

| Step | Tasks | Live gate |
|---|---|---|
| 1 Splitter | 1 | smoke checks pass (splitter not yet wired in) |
| 2 Store with exact copies | 2–6 | second search on a finished ~84 MB build makes 1 request; a search hit read back starts exactly on its line; two parallel searches download the log once |
| 3 Stop early, resume | 7 | first search for a word near the middle downloads about half the log; a later search beyond it re-downloads only the overlap; parallel searches at ~30% and ~80% each answer as their text arrives and the log downloads once, to ~80% |
| 4 Fast path | 8 | 100 word searches on the local copy under 20 s |
| 5 Aliases | 9 | smoke checks pass |
| 6 Retries, pooling | 10 | smoke checks pass |

---

### Task 1: Line splitter

**Files:**
- Create: `src/mcp_jenkins_client/log_lines.py`
- Modify: `src/mcp_jenkins_client/tools/builds.py` (`_utf8_boundary` → import `utf8_boundary` from `log_lines`)
- Test: `tests/test_log_lines.py`

**Interfaces:**
- Produces:
  - `MAX_LINE_BYTES: int = 64 * 1024`
  - `utf8_boundary(data: bytes, end: int) -> int` — today's `_utf8_boundary`, moved unchanged.
  - `iter_lines(chunks: Iterable[bytes], start_offset: int = 0, first_line: int = 1) -> Iterator[tuple[int, int, str]]` — yields `(line_number, offset, text)`; `offset` counts bytes of the received text from `start_offset`; `text` is the line without `\n` and without one trailing `\r`, decoded UTF-8 with `"replace"`. Pieces of an overlong line share its `line_number` (a change from today: line numbers now count newlines, so they stay absolute when scanning starts mid-log).

- [ ] **Step 1: Write the failing tests** in `tests/test_log_lines.py`. A test-local `reference(data, max_bytes)` builds the expected output with `bytes.split(b"\n")` plus fixed cuts at multiples of `max_bytes` from each line start (only while the remaining run is longer than `max_bytes`), each cut moved back with `utf8_boundary`.
  - `test_matches_reference_for_every_chunk_size` — with `MAX_LINE_BYTES` monkeypatched to 8, for logs `b"a\nbb\nccc\n"`, `b"a\r\nbb\r\n"`, `b"a\r\nbb\nc"`, `"x✓y\n".encode() * 5`, `b"y" * 30 + b"\n"`, and chunk sizes 1..9: `list(iter_lines(chunked(log, n))) == reference(log, 8)`.
  - `test_overlong_run_splits_at_fixed_positions` — MAX 8, `b"x" * 20 + b"\n"` → offsets `[0, 8, 16]`, texts of 8, 8, 4 bytes, all `line_number == 1`.
  - `test_run_of_exactly_max_ending_in_crlf_is_one_piece` — MAX 8, `b"x" * 8 + b"\r\n"` and `b"x" * 16 + b"\r\n"` yield one and two pieces respectively, and the last piece's text has no `\r`.
  - `test_cut_moves_back_to_a_character_boundary` — MAX 8, `"xxxxxxx✓yy\n".encode()` → first piece is `"xxxxxxx"`.
  - `test_start_offset_and_first_line` — `iter_lines([b"a\nb\n"], start_offset=100, first_line=7)` → `[(7, 100, "a"), (8, 102, "b")]`.
  - `test_is_linear_time` — 20 MB of 80-byte lines in 1 MB chunks completes in under 2 s.

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_log_lines.py -v` — expected: FAIL with `ModuleNotFoundError: mcp_jenkins_client.log_lines`.

- [ ] **Step 3: Implement `log_lines.py`.** Scan the buffer by index: keep a position into the current buffer, slice each line once, and drop consumed bytes once per chunk (never `buf = buf[i + 1:]` per line). A pending run without a newline is cut at `MAX_LINE_BYTES` from its line start only while it is strictly longer, at `utf8_boundary(...)`. Replace `_utf8_boundary` in `tools/builds.py` with the imported `utf8_boundary`.

- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — expected: all pass.

- [ ] **Step 5: Gate 1.** Run `scripts/verify_live.py` as described above; all checks pass. Record the `test_is_linear_time` duration and today's `iter_console_lines` on the same 20 MB (≥ 10× slower) in the commit message.

- [ ] **Step 6: Commit** — `git add src/mcp_jenkins_client/log_lines.py src/mcp_jenkins_client/tools/builds.py tests/test_log_lines.py && git commit -m "perf: linear-time line splitter"`

---

### Task 2: Fake Jenkins and cache isolation for tests

**Files:**
- Create: `tests/fake_jenkins.py`
- Modify: `tests/conftest.py`
- Test: `tests/test_fake_jenkins.py`

**Interfaces:**
- Produces (test-only):
  - `class FakeJenkins` with attributes `raw: bytes` (mutable, grows for running builds), `running: bool`, `charset: str = "utf-8"`, `timestamp: int = 1_700_000_000_000`, `chunk_size: int = 4096`, `framing: str = "chunked"` (`"chunked"`, `"length"` or `"close"`), `fail_after: int | None` (raise `requests.exceptions.ChunkedEncodingError` after that many body bytes), `throttle: threading.Event | None` (each chunk waits on it, for parallel tests), `deleted: bool = False` (the key request raises `jenkins.NotFoundException`), and counters `starts: list[int]` (every progressiveText `start` requested), `bytes_sent: int`, `closed: int` (responses closed).
  - `FakeJenkins.sends(raw: bytes) -> bytes` — the transformation: `raw.decode(charset, "replace")`, every lone `\n` → `\r\n`, `.encode("utf-8")`.
  - `FakeJenkins.install(mock_client) -> None` — sets `mock_client.jenkins_request.side_effect` to answer `.../api/json?tree=timestamp` (or `number,timestamp`) and `.../logText/progressiveText?start=N` (a start past `len(raw)` restarts from 0; headers `X-Text-Size`, `X-More-Data` when `running`, and the framing header; a streamed response object whose `iter_content` yields `chunk_size` pieces and whose `close()` increments `closed`).
- Produces (conftest): an autouse fixture `isolated_cache(tmp_path, monkeypatch)` that sets `XDG_CACHE_HOME` and `HOME` to `tmp_path`, plus a fixture `fake(mock_client) -> FakeJenkins` that installs a `FakeJenkins`.

- [ ] **Step 1: Write the failing tests** in `tests/test_fake_jenkins.py`: `test_sends_lf_as_crlf_and_keeps_crlf` (`sends(b"a\nb\r\n") == b"a\r\nb\r\n"`); `test_orphan_bytes_become_replacement_characters` (`sends("✓".encode()[1:]) == "��".encode()`); `test_cp1251_is_reencoded` (`charset="cp1251"`, `sends("я\n".encode("cp1251")) == "я\r\n".encode()`); `test_start_past_end_restarts_from_zero`; `test_running_build_sets_more_data`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_fake_jenkins.py -v` — expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement** `tests/fake_jenkins.py` and the two fixtures.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — expected: all pass.
- [ ] **Step 5: Commit** — `git commit -m "test: fake Jenkins progressive-text endpoint and cache isolation"`

---

### Task 3: Log store — exact copies, single reader

**Files:**
- Create: `src/mcp_jenkins_client/log_text.py`
- Modify: `src/mcp_jenkins_client/config.py` (add `jenkins_log_cache_mb: int = 1024`)
- Test: `tests/test_log_text.py`

**Interfaces:**
- Consumes: `get_jenkins_client`, `pagination.build_url`, `log_lines.utf8_boundary`.
- Produces:
  - `HEADER_BYTES = 256` — every copy file starts with a JSON object padded with spaces to 255 bytes plus `\n`: `{"v": 1, "kind": "exact"|"estimate", "raw": int, "margin": int, "finished": bool}`. Text offsets exclude the header.
  - `build_key(job_name: str, build_number: int, timestamp: int) -> str` — sha256 hex of `f"{server}\n{job_name}\n{build_number}\n{timestamp}"`.
  - `cache_dir() -> Path | None` — the directory (created) or `None` when the cache is disabled. (Ownership/permission rules land in Task 5.)
  - `log_chunks(job_name: str, build_number: int, start: int = 0, timestamp: int | None = None) -> ContextManager[LogReader]`.
  - `class LogReader` — iterable over `bytes` chunks of text from `start` (local copy first, then download); properties `length: int` (text bytes known so far) and `finished: bool` (true once the log is known complete).
- Behavior in this task: no copy, or a non-finished copy → download from the copy's raw size to the current end (`exact` resume), appending; save at the end of the response with `os.replace` from a temp file named `<key>.tmp-<pid>-<random>`; a longer copy already on disk is kept instead; a response without chunked or Content-Length framing is not saved; `X-Text-Size` below the copy's raw size discards the copy and starts from 0; a finished copy is read with only the key request.

- [ ] **Step 1: Write the failing tests** (all use the `fake` fixture):
  - `test_first_read_downloads_and_saves_a_finished_copy` — `fake.raw = b"a\nb\n"`; reading all chunks returns `fake.sends(fake.raw)`; one file `*.log` exists with header kind `exact`, `finished: true`, `raw == 4`.
  - `test_finished_copy_needs_only_the_key_request` — second read: `fake.starts` unchanged and exactly one more `api/json` request.
  - `test_running_build_appends_only_what_was_added` — `fake.running = True`; read; `fake.raw += b"c\n"`; read again → `fake.starts == [0, 4]` and text equals `fake.sends(b"a\nb\nc\n")`.
  - `test_new_timestamp_never_reuses_a_copy` — change `fake.timestamp`; next read requests `start=0`.
  - `test_shrunken_log_restarts_from_zero` — running copy at raw 10; `fake.raw` replaced by 4 bytes → result equals the new log.
  - `test_longer_copy_on_disk_is_kept` — write a longer valid copy for the key before a save; after the save the longer one remains.
  - `test_unframed_response_is_not_saved` — `fake.framing = "close"` → text returned, no `*.log` file.
  - `test_deleted_build_raises_and_serves_no_copy` (Review Focus 2) — after a saved copy, set `fake.deleted = True` → `pytest.raises(jenkins.NotFoundException)` on entering `log_chunks`, and no text is yielded.
  - `test_reader_from_offset` — `log_chunks(..., start=3)` yields the text from byte 3.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_log_text.py -v` — expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement** `log_text.py` and the setting. Stream with `client.jenkins_request(requests.Request("GET", build_url(job, n, "logText/progressiveText"), params={"start": s}), stream=True)`; always `response.close()` in `finally`; framing = `Transfer-Encoding: chunked` or a `Content-Length` header. Touch the copy's mtime on read.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — expected: all pass.
- [ ] **Step 5: Commit** — `git commit -m "feat: log store with exact local copies"`

---

### Task 4: Shared download for parallel readers

**Files:**
- Modify: `src/mcp_jenkins_client/log_text.py`
- Test: `tests/test_log_text_parallel.py`

**Interfaces:**
- Consumes: Task 3's `log_chunks`/`LogReader`; `server.report_progress`.
- Produces: no new public names. Internally a per-key `_Download` (background `threading.Thread` writing to the temp file; `published: int` and `error` under a `threading.Condition`; a reader count) in a module registry guarded by one lock. All temp-file writes go through `_write_chunk(fh, data: bytes) -> None`, the seam tests patch.
- Behavior in this task: one active download per key per process; the first reader needing text past the copy starts it, later readers join; each reader yields data as `published` grows and may leave at any time; the download runs to the end of the response and saves (stopping early comes in Task 7); an error is delivered to every registered reader and kept until they all leave; a later reader starts a new download; readers call `report_progress(published, None, f"downloaded {published // 1_000_000} MB")` at least once per MB while waiting; a write failure (`OSError`) fails the waiting readers with `RuntimeError("log cache write failed; retry")` and turns the cache off for the process; readers register in `__enter__` and unregister in `__exit__`.

- [ ] **Step 1: Write the failing tests** (`fake.throttle` = an `Event` the test sets step by step; readers run in threads):
  - `test_readers_answer_as_their_text_arrives` — readers needing the first 10%, 50% and 90% of a 100-line log return in that order while the download is throttled; `fake.starts == [0]`.
  - `test_late_reader_joins_the_running_download` — a reader starting mid-download gets the full correct text; still one `start`.
  - `test_error_reaches_every_registered_reader` — `fake.fail_after = 50`; two waiting readers both raise; a reader that started later starts a new download (`len(fake.starts) == 2`).
  - `test_reader_leaving_through_an_exception_unregisters` — an exception inside the `with` block; the download still finishes and saves.
  - `test_write_failure_fails_readers_once_then_reads_uncached` — monkeypatch `log_text._write_chunk` to raise `OSError` after one chunk; waiting readers raise `RuntimeError` mentioning "log cache write failed"; the next read returns the full correct text and writes nothing.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_log_text_parallel.py -v` — expected: FAIL (readers each start a download, ordering and counts wrong).
- [ ] **Step 3: Implement** the shared download in `log_text.py`.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — expected: all pass, three consecutive runs (catch flaky ordering).
- [ ] **Step 5: Commit** — `git commit -m "feat: one shared download per build for parallel readers"`

---

### Task 5: Disk policy and running without the cache

**Files:**
- Modify: `src/mcp_jenkins_client/log_text.py`
- Test: `tests/test_log_text_disk.py`

**Interfaces:**
- Consumes: Tasks 3–4.
- Produces: `evict(directory: Path, cap_bytes: int, now: float | None = None) -> None`.
- Behavior: `cache_dir()` creates the directory, `chmod 0o700`s it, and returns `None` (cache off) when `JENKINS_LOG_CACHE_MB` is 0 or (POSIX) the directory's `st_uid` is not `os.getuid()`; any exception from cache setup is printed as one line to stderr and turns the cache off. `evict` deletes `*.log` older than 7 days and `*.tmp-*` older than 1 hour, then the oldest `*.log` by mtime until the total is under the cap; deletion errors are ignored. It runs after each save. A copy whose own size exceeds the cap serves the current download and is deleted instead of kept. A failed `os.replace` (e.g. Windows, target open in another process) skips that save without failing the reader. Without the cache, `log_chunks` streams from byte 0 without writing and stops when the reader stops.

- [ ] **Step 1: Write the failing tests:** `test_cache_dir_is_private`; `test_cache_dir_owned_by_someone_else_disables_the_cache` (monkeypatch `os.getuid`); `test_cache_off_writes_nothing_and_stops_early` (`JENKINS_LOG_CACHE_MB=0`; reading the first chunk then leaving → no files, `fake.bytes_sent` less than the full text); `test_evict_expires_old_copies_and_stale_temp_files` (set mtimes with `os.utime`; a 30-minute-old temp file survives); `test_evict_removes_oldest_past_the_cap`; `test_copy_larger_than_the_cap_is_served_not_kept`; `test_cache_setup_error_goes_to_stderr_and_reads_still_work` (`capsys`: stdout empty); `test_failed_replace_skips_the_save` (monkeypatch `os.replace` to raise `PermissionError`: the read returns the full text, no `*.log` written, the temp file removed).
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_log_text_disk.py -v` — expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — expected: all pass.
- [ ] **Step 5: Commit** — `git commit -m "feat: log cache retention, cap and cache-off mode"`

---

### Task 6: Tools on the store; delete the conversion layer

**Files:**
- Create: `src/mcp_jenkins_client/log_search.py`
- Modify: `src/mcp_jenkins_client/tools/builds.py` (`search_build_console`, `get_build_console_output`), `src/mcp_jenkins_client/pagination.py` (delete `fetch_console_chunk`, `iter_console_lines`, `to_log_position`, `log_position_slack`, `log_positions_exact`, `_header_int`, `MAX_LINE_BYTES`), `scripts/verify_live.py`, `README.md`, `CLAUDE.md`
- Test: `tests/test_log_search.py`; rewrite the console/search tests in `tests/test_tools_builds.py` (delete `console_response`, `stream_response`, `jenkins_sends`, `fake_progressive_text`, `_read_all_pages`, `_true_raw_length` and the tests built on them, replacing them as listed below); delete the `fetch_console_chunk`, `iter_console_lines` and conversion tests in `tests/test_pagination.py`.

**Interfaces:**
- Consumes: `log_text.log_chunks`, `log_lines.iter_lines`, `log_lines.utf8_boundary`.
- Produces:
  - `log_search.search(job_name: str, build_number: int, pattern: str, *, context_lines: int, max_matches: int, ignore_case: bool, from_offset: int, count_all: bool, timestamp: int | None = None) -> dict` with keys `matches` (each `line_number`, `byte_offset`, `line`, `before`, `after`), `returned`, `total_matches`, `truncated`, `scanned_all`, `next_offset`, `lines_scanned`, `pattern`.
  - Tool signature `search_build_console(job_name: str, build_number: int, pattern: str, context_lines: int = 2, max_matches: int = 50, ignore_case: bool = True, from_offset: int = 0, count_all: bool = False) -> str`.
  - `get_build_console_output(job_name: str, build_number: int, offset: int = 0, limit: int = 10000) -> str` → `{"output", "offset", "next_offset", "total_size", "has_more"}`; `total_size` is the text length known so far.
- Rules: compile the pattern before opening the log. The search always reads `log_chunks(start=0)`: up to `from_offset` it only counts lines and keeps the last `context_lines` of them, so line numbers are absolute and context before `from_offset` is available even when that text had not been downloaded yet (reading the local part costs milliseconds). Matching starts at the first line that begins at or after `from_offset`; `from_offset` < 0 → 0. Scanning stops once `max_matches` matches and their `after` context are collected, unless `count_all`; `scanned_all` says whether it reached the end; `next_offset` = start of the line after the last returned match (the text length if none and scanned to the end). Clip `line`/context to `MAX_LINE_CHARS`; stop collecting at `SEARCH_CHAR_BUDGET`. Window: read until `offset + limit + 4` bytes or the end, cut with `utf8_boundary`, `next_offset = offset + len(window)`, `has_more = next_offset < reader.length or not reader.finished`; offset past the end of a finished log → `""`. Report progress every `PROGRESS_EVERY_LINES` lines.

- [ ] **Step 1: Write the failing tests** (`fake` fixture):
  - `test_hit_reads_back_exactly_on_its_line` — parametrized over LF, CRLF, mixed, invalid-byte (`b"\xff\x80"`), and `charset="cp1251"` logs: for every match, `get_build_console_output(offset=m["byte_offset"], limit=len(m["line"]) + 2)["output"].startswith(m["line"])`.
  - `test_paging_joins_back_into_the_full_text` — same logs, `limit=7`: joined outputs `== fake.sends(fake.raw).decode("utf-8", "replace")`.
  - `test_from_offset_pages_every_match_exactly_once` — 30 matches, `max_matches=7`: following `next_offset` collects 30 distinct `byte_offset`s.
  - `test_count_all_gives_the_exact_total` and `test_total_matches_is_at_least_when_stopped_early`.
  - `test_absolute_line_numbers_from_an_offset`.
  - `test_empty_log` and `test_log_without_trailing_newline` (Review Focus 1).
  - `test_offsets_past_the_end_negative_and_mid_line` (Review Focus 3).
  - `test_invalid_regex_raises_before_any_request` (Review Focus 4) — `fake.starts == []`.
  - `test_ten_megabyte_line` (Review Focus 5) — pieces' offsets exact, `len(line) <= 2000`.
  - Keep and port: case sensitivity, `max_matches` cap, context clipping, char budget, no matches.
  - `test_search_through_the_mcp_protocol` in `tests/test_mcp_protocol.py` — the schema accepts `from_offset` and `count_all`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_log_search.py tests/test_tools_builds.py -v` — expected: FAIL.
- [ ] **Step 3: Implement** `log_search.py` (per-line `re.search` on `iter_lines` text), rewrite the two tools, delete the conversion layer and its tests, and update `scripts/verify_live.py`: replace the `fetch_console_chunk` checks with (a) `X-Text-Size` read from response headers only, (b) "second search uses the local copy" (wrap `client.jenkins_request` to count `progressiveText` requests: 1 on the first search, 0 on the second), (c) two parallel searches → one download, and (d) the round-trip check with exact landing (no slack). Print both searches' timings.
- [ ] **Step 4: Docs.** README: the new search parameters and fields, "`total_matches` is at least … unless `scanned_all`", offsets are positions in the returned text, the cache (location, `JENKINS_LOG_CACHE_MB`, `0` to disable, stores log text on disk, no privacy promise on Windows, Docker volume `-v mcp-jenkins-cache:/root/.cache/mcp-jenkins-client`). CLAUDE.md: replace the "Two byte counts" and `iter_console_lines` bullets with the single rule and the store architecture; change "no retries, no caching" to describe the cache; update the test count.
- [ ] **Step 5: Run** `.venv/bin/python -m pytest -q` — expected: all pass.
- [ ] **Step 6: Gate 2** (see the table).
- [ ] **Step 7: Commit** — `git commit -m "feat!: serve console search and windows from the local log copy"` with a body noting the offset meaning change.

---

### Task 7: Stop early and resume by overlap matching

**Files:**
- Modify: `src/mcp_jenkins_client/log_text.py` (the search already stops at `max_matches` since Task 6; this task changes when the download stops)
- Test: `tests/test_log_text_resume.py`

**Interfaces:**
- Consumes: Tasks 3–6.
- Produces: `lower_bound(start: int, nbytes: int, continuation_bytes: int, crlf: int) -> tuple[int, int]` returning `(bound, margin)` = `(start + (nbytes − continuation_bytes) − crlf, continuation_bytes + crlf)`. Count continuation bytes per chunk with `len(chunk) - len(chunk.translate(None, bytes(range(0x80, 0xC0))))` and CRLF across chunk seams (carry the previous chunk's last byte).
- Behavior changes:
  - The shared download now stops when the last reader leaves: cut to the last line end, `response.close()`, save as `estimate` with `(bound, margin)` computed over everything this download received from its first byte. A reader joining before the close cancels the stop; one arriving after it waits for the save and resumes.
  - Running build: the unfinished last line is cut off; the copy stays `exact` (raw = `X-Text-Size − len(line)`) only if that line is pure ASCII, otherwise `estimate`.
  - A broken stream saves what arrived as `estimate`; one that broke before its overlap was matched keeps the old header.
  - Resume from `estimate` (the algorithm the signatures do not determine):

```text
s = max(0, bound - 72 KB); stream progressiveText?start=s
if X-Text-Size < s: response is from 0 -> go to FROM_ZERO
window = first (margin + 72 KB) bytes of the response
for needle in (copy[-4 KB:], copy[-64 KB:]):
    if needle occurs exactly once in window: append the response from just after it; done
FROM_ZERO: stream from 0, skip len(copy) bytes, require copy[-4 KB:] at offset len(copy) - 4 KB,
           then append the rest; if that check fails, the log was replaced: fail readers, discard copy
```

- [ ] **Step 1: Write the failing tests:**
  - `test_first_match_downloads_only_up_to_it` — 10 000-line log (~300 KB, so 4 KB fake chunks do not decide the outcome), match on line 4000, `max_matches=1`: `fake.bytes_sent` < 60% of the text; copy kind `estimate`.
  - `test_resume_joins_to_a_fresh_download` — parametrized LF, CRLF, mixed, invalid bytes: stop at ~40%, then `count_all` → the copy equals `fake.sends(fake.raw)`; the second request's `start == max(0, bound - 72 * 1024)`.
  - `test_estimate_counts_the_whole_download` — exact copy at raw R, resume, stop early: stored bound == `lower_bound(R, ...)` over everything that download received.
  - `test_cp1251_with_repeated_blocks_never_loses_text` — a 24 KB block repeated 10 times, cp1251: stop, resume, read to the end → equals a fresh download.
  - `test_repetitive_log_uses_the_64kb_needle` and `test_ambiguous_match_falls_back_to_a_checked_download_from_zero` — the fallback never truncates the temp file under a following reader (a reader holding position keeps reading valid text).
  - `test_start_past_end_response_is_treated_as_from_zero`.
  - `test_replaced_log_fails_readers_and_discards_the_copy`.
  - `test_non_ascii_unfinished_line_makes_an_estimate` and `test_ascii_unfinished_line_stays_exact` (running build, seam lands mid-line; the joined text equals a fresh download in the ASCII case).
  - `test_broken_stream_keeps_its_prefix_and_resumes`.
  - `test_parallel_readers_stop_at_the_furthest_need` — throttled; readers needing 30% and 80%; download stops at about 80% and both answer in order.
  - `test_reader_joining_during_the_stop_is_served`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_log_text_resume.py -v` — expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — expected: all pass, three consecutive runs.
- [ ] **Step 5: Gate 3** (see the table). Extend `scripts/verify_live.py` to print bytes downloaded per search.
- [ ] **Step 6: Commit** — `git commit -m "feat: download logs only as far as needed and resume by overlap matching"`

---

### Task 8: Fast path for word patterns

**Files:**
- Modify: `src/mcp_jenkins_client/log_search.py`
- Test: `tests/test_log_search.py`

**Interfaces:**
- Produces: `literal_words(pattern: str) -> list[bytes] | None` — the alternatives as bytes when `pattern` is ASCII, split on `|`, and every alternative is non-empty and contains none of `. ^ $ * + ? { } [ ] \ ( )` (spaces, colons and dashes are fine: `exit code 1`, `ERROR: script returned`); otherwise `None`. The caller lowercases them when `ignore_case`.
- Behavior: with words (and `ignore_case`, or without it using the original case), each line-aligned chunk is lowercased once (`bytes.lower()`) and searched with `bytes.find` per word; matching lines are deduplicated; the result dict is identical to the regex path's.

- [ ] **Step 1: Write the failing tests:** `test_literal_words` (`"error|FAILED|traceback"` → three words; `"exit code 1|ERROR: script returned"` → two; `"err.r"`, `"^ERROR"`, `"a||b"`, `"ошибка"` → `None`); `test_fast_path_equals_regex_path` (random logs of 2000 lines, 50 patterns: identical result dicts, forcing the regex path via monkeypatch); `test_fast_path_speed` (20 MB synthetic local copy: three-word search under 0.5 s).
- [ ] **Step 2: Run** — expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — expected: all pass.
- [ ] **Step 5: Gate 4.** Add a `--repeat 100` option to `scripts/verify_live.py` that runs 100 word searches on the local copy; total under 20 s.
- [ ] **Step 6: Commit** — `git commit -m "perf: substring fast path for word searches"`

---

### Task 9: Build-number aliases

**Files:**
- Create: `src/mcp_jenkins_client/build_ref.py`
- Modify: `src/mcp_jenkins_client/tools/builds.py` (12 tools), `src/mcp_jenkins_client/log_search.py` and `log_text.py` (accept the timestamp)
- Test: `tests/test_build_ref.py`, `tests/test_mcp_protocol.py`

**Interfaces:**
- Produces:
  - `ALIASES = ("lastBuild", "lastSuccessfulBuild", "lastFailedBuild", "lastCompletedBuild")`
  - `resolve_build_number(job_name: str, build_number: int | str) -> tuple[int, int | None]` — `(number, timestamp)`; digits → `(int, None)` without a request; an alias → `GET job_url(job, f"{alias}/api/json")` with `tree=number,timestamp`; 404 → `ValueError(f"{job_name} has no {alias}")`; anything else → `ValueError` listing digits and `ALIASES`.
- The 12 tools taking `build_number: int | str`: `get_build_status`, `wait_for_build`, `get_build_info`, `get_build_console_output`, `search_build_console`, `get_build_env_vars`, `get_build_test_report`, `get_build_stages`, `get_stage_log`, `get_failed_stage_log`, `stop_build`, `get_build_artifact`. `delete_build` keeps `int`. Each tool's first line resolves; when an alias was used and the tool returns a JSON object, add `"build_number"`. The two log tools pass the timestamp on to the store, which then skips its key request. `wait_for_build`'s docstring carries the `lastBuild`-after-`build_job` warning.

- [ ] **Step 1: Write the failing tests:** each alias resolves (one request, `tree=number,timestamp`); `"42"` → `(42, None)` with no request; `"latest"` → `ValueError` naming the aliases; 404 → `ValueError("my-job has no lastSuccessfulBuild")`; `get_build_status(build_number="lastBuild")` includes `"build_number"`; `search_build_console` with an alias makes no separate key request; `delete_build("my-job", "lastBuild")` is rejected; through `tests/test_mcp_protocol.py` the schema of `get_build_status` accepts `42` and `"lastBuild"`.
- [ ] **Step 2: Run** — expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — expected: all pass.
- [ ] **Step 5: Gate 5.** README tool list mentions aliases.
- [ ] **Step 6: Commit** — `git commit -m "feat: accept lastBuild-style aliases for build numbers"`

---

### Task 10: Retries and connection pooling

**Files:**
- Modify: `src/mcp_jenkins_client/server.py`, `src/mcp_jenkins_client/config.py` (add `jenkins_retries: int = 3`), `README.md`, `CLAUDE.md`
- Test: `tests/test_retries.py`

**Interfaces:**
- Produces: `class TimeoutAwareRetry(urllib3.util.Retry)` whose `increment()` re-raises `ReadTimeoutError`, and `ConnectTimeoutError` unless it is a `NewConnectionError`, instead of counting them; `mount_adapter(client: jenkins.Jenkins, retries: int) -> None` mounting `HTTPAdapter(pool_maxsize=40, max_retries=TimeoutAwareRetry(total=retries, backoff_factor=0.5, status_forcelist=(502, 503, 504), respect_retry_after_header=False, raise_on_status=False))` on `"https://"` and `"http://"` of `client._session`. `get_jenkins_client()` builds the client, calls `mount_adapter`, and only then assigns the global.

- [ ] **Step 1: Write the failing tests.** `test_timeout_aware_retry_increment` calls `TimeoutAwareRetry(total=3).increment(method="GET", url="/", error=...)` directly: a `ReadTimeoutError` and a `ConnectTimeoutError` are re-raised; a `NewConnectionError` (a subclass of `ConnectTimeoutError` in urllib3) returns a `Retry` with one fewer attempt. The rest run against a `http.server.ThreadingHTTPServer` on `127.0.0.1` in a fixture, with a real `jenkins.Jenkins(url, timeout=0.2)` and urllib3's backoff sleep monkeypatched to a no-op: GET 503 then 200 → succeeds; streamed GET 503 then 200 → succeeds; POST 503 → one attempt; a handler sleeping 1 s → `ReadTimeout` after one attempt, elapsed < 0.5 s; a 503 with `Retry-After: 300` → retried immediately; after `retries + 1` 503s, `requests.HTTPError` with `response.status_code == 503` is raised (python-jenkins passes non-auth, non-404 HTTP errors through, as `build_job` already relies on); `JENKINS_RETRIES=0` → one attempt; `client._session.get_adapter(url)._pool_maxsize == 40`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_retries.py -v` — expected: FAIL (no retries happen).
- [ ] **Step 3: Implement**, then document `JENKINS_RETRIES` in README and replace the "no retries" line in CLAUDE.md.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest -q` — expected: all pass.
- [ ] **Step 5: Gate 6.**
- [ ] **Step 6: Commit** — `git commit -m "feat: retry transient failures and pool connections"`
