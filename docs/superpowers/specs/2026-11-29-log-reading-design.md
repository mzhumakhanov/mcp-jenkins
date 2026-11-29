# Log reading: a local copy downloaded in chunks on demand, exact positions, aliases, retries

Date: 2026-11-29. Status: draft for approval. Replaces the 2026-11-28 drafts of
this file (per-transformation position conversion; superseded).

## Why

- The workload is one loop: trigger a build, wait, search its log, read around the
  hit. Logs reach 84–160 MB and the link runs at 0.6–1.3 MB/s, so a full download
  takes 1–4 min — and today every search downloads the whole log, even with
  `max_matches=1`, because it always counts every match. One recorded build was
  searched 17 times; the owner wants ~100 searches on a log to be fast without
  loading the link with downloads nobody needs.
- Positions are broken in principle. Tools hand out positions in Jenkins' raw log,
  computed by reconstructing what Jenkins did to the text: lone LF sent as CRLF;
  invalid or orphan bytes sent as U+FFFD (verified live: a start inside `✓` came
  back as two U+FFFD); very likely a non-UTF-8 build charset re-encoded to UTF-8
  with no marker. An unmodelled transformation makes offsets land late, silently.
- Agents guess build numbers (5 recorded errors) and hit transient connection
  drops (2 recorded, both before Jenkins answered).

## Goals

1. Every position a tool returns is a byte offset in the text this server
   returns, exact for any log: line endings, invalid bytes, any charset.
2. A log is downloaded only as far as a call needs it, and what was downloaded is
   kept: later calls (also in later Claude sessions) read the local part and
   download only what is still missing, continuing where the last download
   stopped. On a running build, only what was added.
3. On a local copy, a search for a word or an alternation of words takes ~0.1 s
   per 80 MB, so ~100 searches take seconds. Splitting into lines is linear.
4. `build_number` accepts `lastBuild`, `lastSuccessfulBuild`, `lastFailedBuild`,
   `lastCompletedBuild` (all build tools except `delete_build`).
5. Reads survive dropped connections and HTTP 502/503/504. Timeouts are never
   retried.

## Non-goals

- Caching stage logs, job lists, queue or build status. Stage-log offsets
  (`get_stage_log`, wfapi) were not examined: possible follow-up.
- Downloading ahead in the background (it loads the link with text no call asked
  for).
- A cheap read of the end of a log never downloaded: a window at offset N first
  downloads everything before N (possible follow-up: a tail mode).

## Approaches

| Approach | Verdict |
|---|---|
| Keep raw positions; model each Jenkins transformation | Rejected: open-ended; an unmodelled transformation makes offsets late, undetectably |
| Positions in the text Jenkins sends, over a local copy; download the whole log on first use | Superseded: a search for one word near the start still downloads 80 MB |
| Same, plus a background download after the first answer | Rejected (owner): loads the link with text no call asked for |
| **Same, downloaded in chunks on demand: stop when the call has its answer, resume later by overlap matching** | **Chosen (owner)** |
| Local copy in memory | Rejected (owner chose disk): lost at session end, 160 MB logs |

## Design

### 1. Line splitter

`iter_lines(chunks)` takes an iterator of byte chunks and yields
`(line_number, offset, text)`. It scans by index, not by copying the rest of the
buffer per line (today's version is quadratic within a 1 MB chunk: 4.96 s per
10 MB vs 0.023 s for `bytes.split`). A run longer than `MAX_LINE_BYTES` without a
newline is split at fixed positions from the start of the line (only while
strictly longer, so a CR never leaves its LF), each cut moved back to a UTF-8
character boundary. Output does not depend on how the bytes were chunked.

### 2. Log store (`log_text.py`)

**The copy.** One file per build, `<key>.log`: a small fixed-size header, then the
text exactly as Jenkins sent it, from byte 0 to where downloading last stopped,
always ending at a line end. Offsets exclude the header. Keeping the metadata in
the header means one `os.replace` swaps text and metadata together. Kinds:

- `exact`, with a raw size: the copy ends at a known raw position, a response's
  `X-Text-Size` (minus an unfinished last line that was cut off, which is allowed
  only when that line is pure ASCII: no LF means no added CR, so its raw length
  equals its sent length).
- `estimate`, with a lower bound of the raw position of the end and the bound's
  error margin (both needed to resume).
- `finished`: exact, and the log was complete (no `X-More-Data: true`).

**Lower bound.** A download D that started at raw position `s` (exact: we chose
it) has, after receiving bytes `b` counted from D's first byte (overlap and any
leading U+FFFD included), reached raw position at least
`s + code points(b) − CRLF count(b)`: every character comes from at least one
raw byte, except a CR Jenkins added before an LF. That holds for any
ASCII-compatible charset (UTF-8, cp1251, …), so the bound is never past the true
position. It is exact for ASCII LF logs, and early by one byte per CRLF line and
per extra byte of a multi-byte character. The true position is at most
`s + len(b)`, so the error margin is `len(b) − code points(b) + CRLF count(b)`.

**Key.** `GET <build>/api/json?tree=timestamp` (skipped when alias resolution
already returned the timestamp). Key = sha256 of server URL, job, build number and
timestamp, so a recreated job or a branch restarting at #1 never reuses a copy.

**`log_chunks(job, build, start=0)`** — the one way tools read a log: a context
manager yielding an iterator over the text from offset `start`, the local copy
first, then the build's shared download as it extends the copy. Entering
registers the reader and leaving unregisters it, so a reader's lifetime is
explicit. A finished copy needs no request beyond the key.

**Resuming** (the copy is not finished and a reader needs more):

- `exact`: request `progressiveText?start=<raw size>` and append.
- `estimate`: request `start = max(0, bound − 72 KB)`. Look for the copy's last
  4 KB within the first (error margin + 72 KB) of the response; if it is not
  unique there, look for the last 64 KB instead (same response). Exactly one
  match: continue after it.
- No unique match, or the response came from byte 0 (its `X-Text-Size` is below
  the requested start): download from 0, skip `len(copy)` bytes, check that the
  copy's last 4 KB sits at its known offset, and continue. Slower, but it never
  rewrites text that readers are already following.
- The log was replaced (`X-Text-Size` below the copy's raw size, or that check
  fails): fail the active readers with a clear error and discard the copy; the
  next call starts fresh.
- Reading a response to its end makes the copy `exact` (or `finished`), so later
  resumes need no matching.

**Saving.** New text goes to a temp file seeded with the old copy, swapped in
with `os.replace`, so readers in other processes never see a half-written file. A
longer copy of the same build already on disk (another process got further) is
kept instead. Only a response with chunked or Content-Length framing counts as
having ended (a body framed by connection close can be truncated silently). A
broken stream keeps what arrived, as an `estimate`; if it broke before its overlap
was matched, nothing is appended and the old header stays. A running build's
unfinished last line is cut off (the reader still sees it; the next download
resends it whole); the copy stays `exact` only under the ASCII rule above,
otherwise it becomes an `estimate`.

**One shared download per build, any number of readers.** Within a process, each
build has at most one active download: a background thread that appends to the
temp file and publishes its length under a lock with a condition variable.

- The first reader that needs text beyond the copy starts it; later readers join
  it.
- Every reader follows the growing file and returns **as soon as it has its
  answer**, independently of the others.
- The download keeps reading while any reader is registered, even if all are
  momentarily scanning text already on disk (pausing a network read could get the
  stream dropped). When the last one leaves, it stops, cuts back to a line end,
  closes the response (`response.close()`, never `release_conn()`: a half-read
  connection must not go back to the pool) and saves. A reader that joins before
  the close cancels the stop; one that arrives after it waits for the save and
  starts a new resume.
- A download error is kept until every reader has left, so readers still scanning
  local text get it too; a reader arriving later starts a new download.
- Readers report progress from the published length; the download thread has no
  MCP request of its own to report to.
- A write failure mid-download (e.g. a full disk): the waiting readers get one
  clear error ("log cache write failed; retry"), and the cache is off for the
  rest of the process, so the retried call reads straight from Jenkins. (Chosen
  over moving each reader to its own stream: one failed call in a rare case
  instead of a second download path.)

Separate MCP processes (separate Claude sessions) download independently; the
atomic swap and the keep-the-longer-copy rule make that only slower, never wrong
(a race can still let a shorter copy win). On Windows a failed `os.replace`
(target open in another process) skips that save.

**Without the cache** (`JENKINS_LOG_CACHE_MB=0`, or any cache error, including a
full disk): nothing is written; `log_chunks` streams from byte 0 and stops when
the consumer stops. Positions are the same. Correctness never depends on the
cache; only speed does.

**Disk.** `$XDG_CACHE_HOME/mcp-jenkins-client/logs/` (default
`~/.cache/mcp-jenkins-client/logs/`), `chmod 0700`, disabled if not owned by the
current user (no privacy promise on Windows). Cap `JENKINS_LOG_CACHE_MB` (default
1024) counts bytes written. A copy that would exceed the cap on its own serves
the current download and is then deleted instead of kept. After each save: delete copies older than 7 days and
temp files older than 1 hour, then the oldest copies until under the cap. Errors
go to stderr (stdout is the MCP channel). Docker: mount a volume on
`/root/.cache/mcp-jenkins-client` to keep the cache across sessions. Downloads
report progress per MB.

### 3. Tools

- **`search_build_console(pattern, context_lines, max_matches, ignore_case,
  from_offset=0, count_all=False)`** scans `log_chunks(from_offset)` and stops as
  soon as it has `max_matches` (so `max_matches=1` finds the first match and
  downloads only up to it), unless `count_all` makes it read to the end for an
  exact count. Returns `matches` (`byte_offset` = offset in the text),
  `total_matches`, `scanned_all`, and `next_offset` — the start of the line after
  the last returned match; pass it as `from_offset` to get the next batch, so
  paging returns every match exactly once. Context lines before a match that sit
  before `from_offset` are read from the copy. `offsets_exact` and `offset_slack`
  go.
- **Behavior change to document** (docstring and README): `total_matches` now
  counts the matches found so far, so it is "at least" whenever `scanned_all` is
  false; pass `count_all=true` for an exact total. Offsets change meaning
  (positions in the returned text instead of Jenkins' raw log).
- **Fast path:** a pattern that is an ASCII word or an alternation of ASCII words
  (most agent patterns, e.g. `error|FAILED|traceback`) is matched by lowercasing
  each line-aligned chunk and searching for each word with `bytes.find`; any other
  pattern uses `re.search` per line, as today. Measured on 77 MB: one word
  ~70 ms, three words ~120 ms, versus 680 ms per line and 345–856 ms for a bytes
  regex.
- **`get_build_console_output(offset, limit)`** reads `[offset, offset + limit)`
  from `log_chunks(offset)`, the end moved back to a UTF-8 character boundary;
  `next_offset` is that end; `has_more` while text remains or the build runs.
- Deleted: `to_log_position`, `log_position_slack`, `log_positions_exact`,
  `fetch_console_chunk`, and CRLF tracking in the splitter.

### 4. Build aliases

The 12 build tools other than `delete_build` take `build_number: int | str`:
digits or one of the four aliases (anything else: `ValueError` listing them).
Each tool's first line calls `resolve_build_number()`, which resolves an alias
with `GET <job>/<alias>/api/json?tree=number,timestamp` (404: "job has no
lastSuccessfulBuild"). JSON object responses gain `"build_number"` when an alias
was used. `wait_for_build`'s docstring warns that `lastBuild` right after
`build_job` is the previous build; use `wait_for_queue_item`'s `build_number`.

### 5. Retries and connection pooling

`JENKINS_RETRIES` (default 3; 0 disables). One `HTTPAdapter(pool_maxsize=40)` is
mounted on `https://` and `http://` of the client's `_session` (python-jenkins'
own adapter is never reached), before the client is published to other threads.
A `Retry` subclass whose `increment()` re-raises read and connect timeouts;
`backoff_factor=0.5`; `status_forcelist=(502, 503, 504)` for GET-style requests;
`respect_retry_after_header=False`; `raise_on_status=False`. Failures **to
connect** (refused, DNS, reset while connecting) are retried for any method; a
failure after the request was sent only for GET-style requests, so a POST is
never repeated. A stream that breaks later keeps what arrived (section 2) and the
next call resumes from it.

## Build order

Each step is its own commit. After each, the executor runs the unit suite and
`scripts/verify_live.py` against a failed Pipeline build over the owner's VPN; a
step is done only when all of these pass:

1. **Line splitter.** Same results as the reference on every test log; at least
   10× faster than today on 20 MB; smoke checks pass.
2. **Log store with exact copies and the shared download; tools read it.** A log
   is downloaded to its current end when a call needs it; offsets are positions
   in the text. Fixes the shipped position bugs and deletes the conversion
   layer. On a finished ~84 MB build: a second search makes one request; a search
   hit read back starts exactly on its line; two parallel searches download the
   log once; smoke checks pass.
3. **Stop early and resume by overlap matching.** On the same build: a first
   search for a word near the middle downloads about half the log (bytes
   measured); a later search beyond it resumes with only the overlap re-sent;
   two parallel searches for words at about 30% and 80% each answer as soon as
   their text arrives, and the log is downloaded once, to about 80%.
4. **Fast path for word patterns.** Same matches as the regex path; 100 word
   searches on the local copy finish in under 20 s.
5. **Build aliases.** Unit tests and smoke checks pass.
6. **Retries and connection pooling.** Unit tests and smoke checks pass.

## Testing

- **Fake Jenkins:** decodes raw bytes (invalid → U+FFFD), sends lone LF as CRLF,
  restarts from 0 for a start past the end, uses chunked framing, counts requests
  and bytes sent; a cp1251 model stands in for a non-UTF-8 build charset.
- **Exactness:** for LF, CRLF, mixed, invalid-byte and cp1251 logs, a hit read back
  with `get_build_console_output` starts exactly on its line, and paging joins
  back into the full text.
- **On demand:** `max_matches=1` downloads only up to the hit; the next search
  resumes from 72 KB before the lower bound, and the joined copy equals a
  fresh download for LF, CRLF, mixed and invalid-byte logs; a cp1251 log and a
  repetitive log fall back to a download from 0 and stay correct; a broken stream
  keeps its prefix and resumes; `from_offset` paging returns every match once;
  `count_all` gives the exact total; the fast path returns the same matches as
  the regex path; a repetitive log resolves with the 64 KB needle inside the
  same response; a cp1251 log whose blocks repeat never loses or duplicates text
  (the code-point bound never overshoots); a fallback skips `len(copy)` bytes of a
  download from 0 and never rewrites what readers follow; an unfinished last line
  that is not ASCII turns the copy into an `estimate`; after a resume
  from an exact point followed by an early stop, the next estimate counts only
  the text received since that point; context lines before `from_offset` come
  from the copy; a log larger than the cap is served but not kept.
- **Store:** a finished copy costs one request; a running build downloads only
  what was added, and its unfinished last line is not saved; a new timestamp
  never reuses a copy; a shrunken log restarts; a longer copy on disk is not
  replaced by a shorter one;
  cap, expiry, temp-file cleanup; with the cache disabled nothing is written; an
  autouse fixture points `XDG_CACHE_HOME`/`HOME` at `tmp_path`.
- **Parallel readers:** with a throttled fake download, readers needing 10%, 50%
  and 90% each return as soon as their text has arrived (in that order), the log
  is requested once and downloaded only to 90%; a reader joining mid-download
  gets the same results as one that started first; when every reader is
  satisfied the download stops and the copy is saved; a reader joining during the
  stop is served (no hang, no second download); a failed download gives every
  registered reader the error and keeps what arrived, and a later reader starts a
  new one; a write failure mid-download moves readers to their own streams;
  readers leaving through an exception unregister (context manager).
- **Splitter:** equals a reference (`bytes.split` plus fixed-position cuts) for
  chunk sizes 1 to `MAX_LINE_BYTES + 1`; linear time on 20 MB.
- **Aliases:** each resolves; unknown strings are rejected; the MCP schema accepts
  `42` and `"lastBuild"`; `delete_build` rejects aliases.
- **Retries** (local HTTP server): 503 then 200 succeeds; POST not retried; read
  and connect timeouts not retried; `Retry-After` ignored; `JENKINS_RETRIES=0`.
- **Live** (`scripts/verify_live.py`): first and second search timings, bytes
  downloaded and request counts; round-trip lands exactly on the line.

## Left to the builder

Module layout beyond `log_text.py`, the header format, docstring and README wording, and the README/CLAUDE.md updates
that replace the "two byte counts" notes with the single rule above.
