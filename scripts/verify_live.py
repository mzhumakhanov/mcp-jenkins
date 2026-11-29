#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT
"""Live smoke test for mcp-jenkins-client against a real Jenkins server.

The unit suite is entirely mock-based. This exercises the paths that can only
fail against a real server: the progressive-log API, the local log copy (one
download shared by parallel searches, later searches read it), search offsets
that read back exactly on their line, multibranch URL encoding, and the wfapi
stage drill-down. It uses a fresh temporary log cache, so the first search
always downloads the log. The stop-early gate then repeats this on fresh
caches: a search downloads only up to its match, a later one re-sends only
the overlap, and parallel searches stop at the furthest need. Every search
reports the bytes it downloaded.

STRICTLY READ-ONLY — never triggers, stops, cancels or deletes anything.
Credentials come from a .mcp.json (or the environment) and are never printed.

It imports the package directly from src/, so it needs no MCP session and no
server restart: it tests the code as it exists on disk right now.

Usage:
    # list candidate jobs (uses ./.mcp.json by default)
    python3 scripts/verify_live.py

    # verify a specific job; a FAILED Pipeline build exercises the most
    python3 scripts/verify_live.py --job "folder/my-app/multibranch/feature%2Fmain" --build 31

    # credentials from elsewhere
    python3 scripts/verify_live.py --mcp-json ~/some/project/.mcp.json --job ...
"""
import argparse
import atexit
import json
import os
import re
import shutil
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "src"))

PASS, FAIL = "PASS", "FAIL"
results = []


def check(name, fn):
    """Run one check, record and print its outcome. Never raises."""
    try:
        detail = fn()
        results.append((PASS, name, detail or ""))
        print(f"  PASS  {name}" + (f" — {detail}" if detail else ""))
        return True
    except AssertionError as e:
        results.append((FAIL, name, str(e)))
        print(f"  FAIL  {name} — {e}")
    except Exception as e:
        results.append((FAIL, name, f"{type(e).__name__}: {e}"))
        print(f"  FAIL  {name} — {type(e).__name__}: {e}")
    return False


def pick_pattern(text, target):
    """A regex whose first match is a line near byte ``target`` of the sent text:
    a word (or the whole line) whose first occurrence is on that line."""
    low = text.lower()
    pos = min(target, len(text) - 1)
    for _ in range(500):
        end = text.find(b"\n", pos)
        if end < 0:
            break
        start = text.rfind(b"\n", 0, end) + 1
        line = text[start:end]
        if line.endswith(b"\r"):  # the search matches lines without their terminator
            line = line[:-1]
        if line.isascii():
            for token in line.split():
                if len(token) >= 5 and start <= low.find(token.lower()) < end:
                    return re.escape(token.decode()), start
            if len(line) <= 2000 and low.find(line.lower()) == start:
                return re.escape(line.decode()), start
        pos = end + 1
    raise AssertionError(f"no line with a unique first occurrence near offset {target}")


def load_creds(mcp_json):
    path = os.path.expanduser(mcp_json)
    if not os.path.exists(path):
        raise SystemExit(
            f"no such file: {path}\n"
            "Pass --mcp-json, or export JENKINS_URL / JENKINS_USERNAME / JENKINS_API_TOKEN."
        )
    with open(path) as fh:
        cfg = json.load(fh)
    for name, srv in (cfg.get("mcpServers") or {}).items():
        env = srv.get("env") or {}
        if "JENKINS_URL" in env:
            os.environ.update({k: v for k, v in env.items() if k.startswith("JENKINS_")})
            print(f"credentials loaded from server '{name}' in {path} (values not shown)")
            return
    raise SystemExit(f"no Jenkins server with JENKINS_URL found in {path}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mcp-json", default=os.path.join(REPO, ".mcp.json"),
                    help="config to read JENKINS_* from (default: <repo>/.mcp.json)")
    ap.add_argument("--job", help="full job path, e.g. 'folder/my-app/multibranch/feature%%2Fmain'")
    ap.add_argument("--build", type=int, help="build number (default: latest)")
    ap.add_argument("--pattern", default="error|ERROR|FAILED|Traceback",
                    help="regex for the search round-trip check")
    ap.add_argument("--repeat", type=int, default=0, metavar="N",
                    help="run N word searches on the local copy; the total must stay under 20 s")
    args = ap.parse_args()

    if not all(os.environ.get(v) for v in
               ("JENKINS_URL", "JENKINS_USERNAME", "JENKINS_API_TOKEN")):
        load_creds(args.mcp_json)

    # A fresh log cache: the first search must download, and the user's cache stays untouched.
    cache = tempfile.mkdtemp(prefix="mcp-jenkins-verify-")
    atexit.register(shutil.rmtree, cache, ignore_errors=True)
    os.environ["XDG_CACHE_HOME"] = cache

    import requests
    from mcp_jenkins_client import log_search, log_text, pagination
    from mcp_jenkins_client.server import get_jenkins_client
    from mcp_jenkins_client.tools import builds, jobs, system

    # Count every request and every log byte, to tell a download from a read of the
    # local copy and to measure how far a search downloaded.
    client = get_jenkins_client()
    calls = []  # request URLs; list.append is thread-safe
    starts = []  # progressiveText start parameters
    totals = []  # bytes sent per progressiveText response, appended when it ends
    send = client.jenkins_request

    def counting(req, *args, **kwargs):
        calls.append(req.url)
        response = send(req, *args, **kwargs)
        if kwargs.get("stream") and req.url.endswith("/logText/progressiveText"):
            starts.append(req.params["start"])
            iter_content = response.iter_content

            def counted(chunk_size=None, *a, **k):
                total = 0
                try:
                    for chunk in iter_content(chunk_size, *a, **k):
                        total += len(chunk)
                        yield chunk
                finally:
                    totals.append(total)

            response.iter_content = counted
        return response

    client.jenkins_request = counting

    def settle():
        for d in list(log_text._downloads.values()):
            with d.cond:
                assert d.cond.wait_for(lambda: d.done, timeout=300), "download did not finish"

    def fresh_cache():
        settle()
        for p in log_text.cache_dir().iterdir():
            p.unlink()

    def downloaded(before):
        return sum(totals[before:])

    print(f"\nJenkins : {os.environ['JENKINS_URL']}")
    print(f"code    : {os.path.join(REPO, 'src')}\n" + "=" * 72)

    check("auth / get_whoami",
          lambda: json.loads(system.get_whoami()).get("fullName", "?"))

    if not args.job:
        print("\nNo --job given. Top-level jobs:\n")
        for it in json.loads(jobs.list_jobs(limit=15))["items"]:
            print(f"    {it.get('fullName') or it.get('name')}   [{it.get('color')}]")
        print("\nRe-run with --job '<name>' to verify the build and log paths.")
        return 0

    job = args.job
    build_no = args.build
    if build_no is None:
        page = json.loads(builds.list_builds(job, limit=1))
        assert page["items"], f"no builds found for {job}"
        build_no = page["items"][0]["number"]
    print(f"\njob   : {job}\nbuild : #{build_no}\n" + "-" * 72)

    check("build_url encoding",
          lambda: pagination.build_url(job, build_no).split("/job/")[-1])

    def _status():
        s = json.loads(builds.get_build_status(job, build_no))
        assert "building" in s, f"no 'building' field; got {list(s)[:6]}"
        return f"result={s.get('result')} building={s.get('building')}"

    check("get_build_status (tree-scoped)", _status)

    def _size():
        url = pagination.build_url(job, build_no, "logText/progressiveText")
        request = requests.Request("GET", url, params={"start": 0})
        with closing(client.jenkins_request(request, stream=True)) as response:  # headers only
            size = int(response.headers["X-Text-Size"])
        assert size > 0, "X-Text-Size reported 0 — empty log, or header missing"
        return f"log is {size:,} bytes"

    check("progressiveText reports X-Text-Size", _size)

    def log_requests(urls):
        return sum(url.endswith("/logText/progressiveText") for url in urls)

    def timed_search():
        """A search reading the whole log: its result and seconds."""
        began = time.monotonic()
        res = json.loads(builds.search_build_console(
            job, build_no, args.pattern, context_lines=1, max_matches=5, count_all=True))
        return res, time.monotonic() - began

    found = {}

    def _first():
        before, bytes_before = len(calls), len(totals)
        with ThreadPoolExecutor(2) as pool:
            runs = [f.result() for f in [pool.submit(timed_search) for _ in range(2)]]
        n = log_requests(calls[before:])
        res = runs[0][0]
        found.update(res)
        assert n == 1, f"{n} progressiveText requests; the log should be downloaded once"
        assert runs[1][0]["matches"] == res["matches"], "the two searches disagree"
        return (f"1 progressiveText request, {downloaded(bytes_before):,} bytes, "
                f"{max(s for _, s in runs):.1f} s; "
                f"{res['total_matches']} matches over {res['lines_scanned']:,} lines")

    check("first search: two in parallel download the log once", _first)

    def _second():
        before, bytes_before = len(calls), len(totals)
        res, secs = timed_search()
        urls = calls[before:]
        assert (len(urls), log_requests(urls)) == (1, 0), (
            f"{len(urls)} requests, {log_requests(urls)} progressiveText; "
            "expected only the key request")
        assert res["matches"] == found.get("matches"), "results differ from the first search"
        return f"1 request (the key), {downloaded(bytes_before)} bytes downloaded, {secs:.1f} s"

    check("second search reads the local copy", _second)

    def _roundtrip():
        matches = found.get("matches") or []
        assert matches, "no matches to round-trip (try a different --pattern)"
        for m in matches:
            chunk = json.loads(builds.get_build_console_output(
                job, build_no, offset=m["byte_offset"], limit=len(m["line"].encode()) + 2))
            assert chunk["output"].startswith(m["line"]), (
                f"byte_offset {m['byte_offset']} did not land on the matched line\n"
                f"          expected {m['line'][:60]!r}\n          got      {chunk['output'][:60]!r}"
            )
        return f"{len(matches)} offsets land exactly on their lines"

    check("search byte_offset round-trips", _roundtrip)

    stages = {}

    def _stages():
        st = json.loads(builds.get_build_stages(job, build_no))
        stages.update(st)
        names = [s.get("name") for s in st.get("stages") or []]
        assert names, "no stages returned (not a Pipeline job?)"
        assert "_links" not in st["stages"][0], "_links were not stripped"
        return f"{len(names)} stages: {', '.join(names[:4])}{'...' if len(names) > 4 else ''}"

    if check("get_build_stages", _stages):

        def _stage_log():
            first = stages["stages"][0]
            res = json.loads(builds.get_stage_log(job, build_no, first["id"], limit=2000))
            assert res["total_size"] > 0, (
                f"stage '{first.get('name')}' yielded 0 bytes — the stageFlowNodes "
                "fallback found no step logs"
            )
            return (f"stage '{first.get('name')}' -> {res['total_size']:,} chars "
                    f"via {'step nodes' if res['steps'] else 'stage node'}")

        check("get_stage_log (wfapi drill-down)", _stage_log)

        def _failed():
            res = json.loads(builds.get_failed_stage_log(job, build_no, limit=2000))
            fs = res.get("failed_stage")
            if fs is None:
                return "no failed stage in this build (expected if it succeeded)"
            assert res.get("output"), f"failed stage '{fs['name']}' returned empty output"
            return f"failed stage '{fs['name']}' -> {res['total_size']:,} chars"

        check("get_failed_stage_log", _failed)

    def _params():
        from mcp_jenkins_client.server import get_jenkins_client
        info = builds._job_kind_info(get_jenkins_client(), job)
        return (f"parameterized={builds._is_parameterized(info)} "
                f"multibranch={builds._is_multibranch(info)}")

    check("build_job parameterization probe", _params)

    # Stop-early gate: each scenario starts from a fresh cache, so its first search
    # downloads only as far as it needs and a later one resumes by overlap matching.
    [copy] = log_text.cache_dir().glob("*.log")
    full = copy.read_bytes()[log_text.HEADER_BYTES:]
    size = len(full)
    mid_pat, mid_at = pick_pattern(full, size // 2)
    near_pat, _ = pick_pattern(full, size * 3 // 10)
    far_pat, _ = pick_pattern(full, size * 8 // 10)

    def _gate_first():
        fresh_cache()
        before = len(totals)
        res = json.loads(builds.search_build_console(
            job, build_no, mid_pat, max_matches=1, context_lines=0))
        settle()
        got = downloaded(before)
        assert res["matches"], "the middle word was not found"
        assert 0.35 * size < got < 0.65 * size, (
            f"downloaded {got:,} bytes; expected about half of {size:,}")
        return (f"{got:,} bytes ({got / size:.0%} of the log), "
                f"match at {res['matches'][0]['byte_offset']:,}")

    check("gate: first search stops at its match (~half the log)", _gate_first)

    def _gate_overlap():
        before = len(totals)
        end = json.loads(copy.read_bytes()[:log_text.HEADER_BYTES])["text"]
        pat, _ = pick_pattern(full, end + 2048)
        res = json.loads(builds.search_build_console(
            job, build_no, pat, max_matches=1, context_lines=0))
        settle()
        got = downloaded(before)
        assert res["matches"] and res["matches"][0]["byte_offset"] > mid_at, (
            "the later search did not match beyond the first one")
        assert log_text.OVERLAP <= got < 0.25 * size, (
            f"re-sent {got:,} bytes; expected about the overlap, not the log")
        return (f"{got:,} bytes re-sent (start={starts[-1]:,}), "
                f"match at {res['matches'][0]['byte_offset']:,}")

    check("gate: a later search re-sends only the overlap", _gate_overlap)

    def _gate_parallel():
        fresh_cache()
        before, bytes_before = len(calls), len(totals)

        def run(pat):
            began = time.monotonic()
            res = json.loads(builds.search_build_console(
                job, build_no, pat, max_matches=1, context_lines=0))
            return res, time.monotonic() - began

        with ThreadPoolExecutor(2) as pool:
            near_f, far_f = pool.submit(run, near_pat), pool.submit(run, far_pat)
            near, near_s = near_f.result(timeout=300)
            far, far_s = far_f.result(timeout=300)
        settle()
        got, n = downloaded(bytes_before), log_requests(calls[before:])
        assert near["matches"] and far["matches"], "the 30%/80% words were not found"
        assert n == 1, f"{n} progressiveText requests; expected one shared download"
        assert 0.8 * size <= got < 0.95 * size, (
            f"downloaded {got:,} bytes; expected about 80% of {size:,}")
        assert near_s <= far_s, "the 30% search did not answer first"
        return (f"{got:,} bytes ({got / size:.0%}), 1 request; "
                f"30% search {near_s:.1f} s, 80% search {far_s:.1f} s")

    check("gate: parallel searches stop at the furthest need (~80%)", _gate_parallel)

    if args.repeat:
        def _repeat():
            settle()
            [copy] = log_text.cache_dir().glob("*.log")
            full = copy.read_bytes()[log_text.HEADER_BYTES:]
            first = {}  # plain word -> offset of the first line containing it
            pos = 0
            for line in full.split(b"\n"):
                for token in line.split():
                    if len(token) >= 5 and log_search.literal_words(
                            token.decode("utf-8", "replace")) is not None:
                        first.setdefault(token.lower(), pos)
                pos += len(line) + 1
            words = sorted(first, key=first.get)
            assert len(words) >= args.repeat, f"only {len(words)} distinct plain words in the log"
            pats = [words[len(words) * k // args.repeat].decode() for k in range(args.repeat)]
            # The parallel gate leaves an unfinished copy; one full scan completes it,
            # so every timed search below reads only the local copy.
            builds.search_build_console(job, build_no, pats[-1],
                                        max_matches=1, context_lines=0, count_all=True)
            settle()
            # A tool call re-fetches the timestamp each time (~0.5 s through the auth
            # proxy); fetch it once so the gate times the searches, not the network.
            req = requests.Request("GET", pagination.build_url(job, build_no, "api/json"),
                                   params={"tree": "timestamp"})
            timestamp = client.jenkins_request(req).json()["timestamp"]
            before = len(calls)
            began = time.monotonic()
            for pat in pats:
                res = log_search.search(job, build_no, pat, context_lines=0, max_matches=1,
                                        ignore_case=True, from_offset=0, count_all=False,
                                        timestamp=timestamp)
                assert res["matches"], f"word {pat!r} was not found"
            elapsed = time.monotonic() - began
            assert log_requests(calls[before:]) == 0, "a word search re-downloaded the log"
            assert elapsed < 20, f"{args.repeat} word searches took {elapsed:.1f} s; expected under 20 s"
            return (f"{args.repeat} word searches in {elapsed:.2f} s "
                    f"({elapsed / args.repeat * 1000:.0f} ms each), all from the local copy")

        check(f"gate: {args.repeat} word searches on the local copy", _repeat)

    failures = [r for r in results if r[0] == FAIL]
    print("\n" + "=" * 72)
    print(f"{len(results) - len(failures)}/{len(results)} checks passed")
    if failures:
        print("\nFAILURES:")
        for _, name, detail in failures:
            print(f"  - {name}: {detail}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
