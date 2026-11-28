# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
import re
from urllib.parse import urlsplit

import jenkins
import pytest
import requests
from requests.structures import CaseInsensitiveDict
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.builds import (
    list_builds,
    build_job,
    get_build_info,
    get_build_status,
    wait_for_build,
    get_build_console_output,
    search_build_console,
    get_build_env_vars,
    get_build_test_report,
    get_build_stages,
    get_stage_log,
    get_failed_stage_log,
    stop_build,
    delete_build,
    get_build_artifact,
    get_running_builds,
)


def console_response(body: bytes, total: int | None = None, more: bool = False):
    """Mock a /logText/progressiveText response."""
    resp = MagicMock()
    resp.content = body
    resp.headers = {
        "X-Text-Size": str(total if total is not None else len(body)),
        "X-More-Data": "true" if more else "false",
    }
    return resp


def stream_response(body: bytes, chunk: int = 8):
    resp = MagicMock()
    resp.iter_content.side_effect = lambda chunk_size=None: (
        body[i : i + chunk] for i in range(0, len(body), chunk)
    )
    return resp


def json_response(payload: dict):
    resp = MagicMock()
    resp.text = json.dumps(payload)
    return resp


def test_list_builds(mock_client):
    mock_client.get_job_info.return_value = {
        "builds": [
            {"number": 10, "url": "http://j/job/x/10/"},
            {"number": 9, "url": "http://j/job/x/9/"},
        ]
    }
    result = json.loads(list_builds(job_name="my-job"))
    assert len(result["items"]) == 2
    assert result["items"][0]["number"] == 10
    assert result["total"] == 2
    mock_client.get_job_info.assert_called_once_with("my-job")


def test_list_builds_include_parameters_returns_result_and_parameters(mock_client):
    """Agents scraped actions[parameters] by hand to copy a known-good build's settings."""
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response({"builds": [
        {"number": 12, "url": "http://j/job/x/12/", "result": "SUCCESS", "actions": [
            {"_class": "hudson.model.CauseAction"},
            {"_class": "hudson.model.ParametersAction", "parameters": [
                {"name": "RUN_TESTS", "value": True},
                {"name": "TARGET", "value": "qemu"},
            ]},
            {},
        ]},
        {"number": 11, "url": "http://j/job/x/11/", "result": "FAILURE", "actions": [{}]},
    ]})

    result = json.loads(list_builds(job_name="my-job", include_parameters=True))

    assert result["items"][0] == {
        "number": 12, "url": "http://j/job/x/12/", "result": "SUCCESS",
        "parameters": {"RUN_TESTS": True, "TARGET": "qemu"},
    }
    assert result["items"][1]["parameters"] == {}
    assert result["total"] == 2
    mock_client.get_job_info.assert_not_called()


# --- build_job -------------------------------------------------------------


def test_build_job_no_params(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response({"property": []})
    mock_client.build_job.return_value = 42
    result = json.loads(build_job(job_name="my-job"))
    assert result["queue_id"] == 42
    assert result["endpoint"] == "build"
    mock_client.build_job.assert_called_once_with("my-job", parameters=None)


def test_build_job_param_check_is_tree_scoped(mock_client):
    """Must not pull the whole job object (builds array included) for one property."""
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response({"property": []})
    mock_client.build_job.return_value = 42
    build_job(job_name="my-job")
    req = mock_client.jenkins_request.call_args[0][0]
    assert "builds" not in req.params["tree"]
    mock_client.get_job_info.assert_not_called()


def test_build_job_with_params(mock_client):
    mock_client.build_job.return_value = 99
    params = {"BRANCH": "main", "DEPLOY": "true"}
    result = json.loads(build_job(job_name="my-job", parameters=params))
    assert result["queue_id"] == 99
    mock_client.build_job.assert_called_once_with("my-job", parameters=params)


def test_build_job_parameterized_without_params_uses_build_with_parameters(mock_client):
    """Regression: Jenkins rejects POST /build with 400 for parameterized jobs."""
    mock_client._get_job_folder.return_value = ("", "my-job")
    trigger = MagicMock()
    trigger.headers = {"Location": "http://jenkins.example.com/queue/item/123456/"}
    mock_client.jenkins_request.side_effect = [
        json_response({"property": [
            {"_class": "hudson.model.ParametersDefinitionProperty",
             "parameterDefinitions": [{"name": "RUN_TESTS"}]}
        ]}),
        trigger,
    ]

    result = json.loads(build_job(job_name="my-job"))
    assert result["queue_id"] == 123456
    assert result["endpoint"] == "buildWithParameters"
    mock_client.build_job.assert_not_called()
    assert "buildWithParameters" in mock_client.jenkins_request.call_args[0][0].url


def test_build_job_retries_on_400(mock_client):
    err = requests.HTTPError()
    err.response = MagicMock(status_code=400)
    mock_client.build_job.side_effect = err
    mock_client._get_job_folder.return_value = ("", "my-job")
    resp = MagicMock()
    resp.headers = {"Location": "http://jenkins.example.com/queue/item/7/"}
    mock_client.jenkins_request.return_value = resp

    result = json.loads(build_job(job_name="my-job", parameters={"a": "b"}))
    assert result["queue_id"] == 7
    assert result["endpoint"] == "buildWithParameters"


def test_build_job_propagates_non_400_errors(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response({"property": []})
    err = requests.HTTPError()
    err.response = MagicMock(status_code=500)
    mock_client.build_job.side_effect = err
    with pytest.raises(requests.HTTPError):
        build_job(job_name="my-job")


class FakeTransport(requests.adapters.BaseAdapter):
    """Serves canned responses to a real python-jenkins client, recording each request."""

    def __init__(self, routes):
        super().__init__()
        self.routes = routes  # {(method, path): (status, headers, body)}
        self.seen = []

    def send(self, request, **kwargs):
        key = (request.method, urlsplit(request.url).path)
        self.seen.append(key)
        status, headers, body = self.routes.get(key, (404, {}, b""))
        resp = requests.Response()
        resp.status_code, resp.reason = status, str(status)
        resp.headers = CaseInsensitiveDict(headers)
        resp._content = body
        resp.url, resp.request = request.url, request
        return resp

    def close(self):
        pass


def real_client_on(monkeypatch, routes):
    client = jenkins.Jenkins("https://jenkins.example.com", username="u", password="t", timeout=5)
    transport = FakeTransport(routes)
    client._session.mount("https://", transport)
    import mcp_jenkins_client.server as server_module
    monkeypatch.setattr(server_module, "_jenkins_client", client)
    return transport


def test_build_job_on_multibranch_project_triggers_scan(monkeypatch):
    """POST /build on a multibranch project starts branch indexing and answers 302.

    python-jenkins followed that redirect to the folder's HTML page, which can
    answer 401 even with valid credentials (seen live behind an auth proxy), so
    a scan that had already started was reported as an auth failure.
    """
    job = "/job/folder/job/app/"
    transport = real_client_on(monkeypatch, {
        ("GET", job + "api/json"): (200, {}, json.dumps({
            "_class": "org.jenkinsci.plugins.workflow.multibranch.WorkflowMultiBranchProject",
            "property": [],
        }).encode()),
        ("POST", job + "build"): (302, {"Location": job}, b""),
        ("GET", job): (401, {}, b"Unauthorized"),
    })

    result = json.loads(build_job(job_name="folder/app"))

    assert result["scan_triggered"] is True
    assert transport.seen.count(("POST", job + "build")) == 1
    assert ("GET", job) not in transport.seen, "followed the redirect to the HTML page"


# --- status / waiting ------------------------------------------------------


def test_get_build_status(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response(
        {"number": 42, "result": "SUCCESS", "building": False, "duration": 1000}
    )
    result = json.loads(get_build_status(job_name="my-job", build_number=42))
    assert result["result"] == "SUCCESS"
    assert result["building"] is False
    params = mock_client.jenkins_request.call_args[0][0].params
    assert "result" in params["tree"] and "building" in params["tree"]


def test_wait_for_build_returns_when_finished(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = [
        json_response({"number": 42, "building": True, "result": None}),
        json_response({"number": 42, "building": False, "result": "FAILURE"}),
    ]
    result = json.loads(
        wait_for_build(job_name="my-job", build_number=42, poll_interval_seconds=2)
    )
    assert result["result"] == "FAILURE"
    assert result["timed_out"] is False
    assert result["polls"] == 2


def test_wait_for_build_times_out(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response(
        {"number": 42, "building": True, "result": None}
    )
    result = json.loads(
        wait_for_build(job_name="my-job", build_number=42, timeout_seconds=1)
    )
    assert result["timed_out"] is True
    assert result["building"] is True
    assert "call wait_for_build again" in result["note"]


# --- console output --------------------------------------------------------


def test_get_build_console_output(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = console_response(b"line1\nline2\nline3\n")
    result = json.loads(get_build_console_output(job_name="my-job", build_number=1))
    assert "line1" in result["output"]
    assert result["offset"] == 0
    assert result["total_size"] == 18


def test_get_build_console_output_uses_progressive_api(mock_client):
    """Regression: /consoleText re-downloads the whole log on every windowed read."""
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = console_response(b"tail", total=1_000_000)
    get_build_console_output(job_name="my-job", build_number=1, offset=999_996)
    req = mock_client.jenkins_request.call_args[0][0]
    assert "logText/progressiveText" in req.url
    assert req.params["start"] == 999_996
    mock_client.get_build_console_output.assert_not_called()


def test_get_build_console_output_with_limit(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = console_response(b"a" * 500)
    result = json.loads(
        get_build_console_output(job_name="my-job", build_number=1, limit=100)
    )
    assert len(result["output"]) == 100
    assert result["has_more"] is True


def test_get_build_console_output_clamps_oversized_limit(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = console_response(b"a" * 200_000)
    result = json.loads(
        get_build_console_output(job_name="my-job", build_number=1, limit=500_000)
    )
    assert len(result["output"]) == 100_000
    assert "capped" in result["note"]


def test_get_build_console_output_reports_total_from_header(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = console_response(
        b"0123456789", total=162_880_000, more=True
    )
    result = json.loads(
        get_build_console_output(job_name="my-job", build_number=1, offset=5, limit=3)
    )
    assert result["output"] == "012"
    assert result["next_offset"] == 8
    assert result["total_size"] == 162_880_000
    assert result["has_more"] is True


# --- console search --------------------------------------------------------


LOG = (
    b"starting build\n"
    b"step one ok\n"
    b"ERROR: could not find module\n"
    b"stack line a\n"
    b"stack line b\n"
    b"step two ok\n"
    b"error: second failure\n"
    b"done\n"
)


def test_search_build_console_finds_matches_with_context(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = stream_response(LOG)
    result = json.loads(
        search_build_console(job_name="my-job", build_number=1, pattern="error")
    )
    assert result["total_matches"] == 2
    first = result["matches"][0]
    assert first["line_number"] == 3
    assert first["line"] == "ERROR: could not find module"
    assert first["before"] == ["starting build", "step one ok"]
    assert first["after"] == ["stack line a", "stack line b"]


def test_search_build_console_byte_offsets_are_exact(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = stream_response(LOG)
    result = json.loads(
        search_build_console(job_name="my-job", build_number=1, pattern="^ERROR",
                             ignore_case=False, context_lines=0)
    )
    offset = result["matches"][0]["byte_offset"]
    assert LOG[offset:offset + 5] == b"ERROR"


def test_search_build_console_handles_crlf(mock_client):
    """Windows agents emit CRLF; offsets must still line up."""
    body = b"alpha\r\nERROR here\r\nomega\r\n"
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = stream_response(body)
    result = json.loads(
        search_build_console(job_name="my-job", build_number=1, pattern="ERROR",
                             context_lines=0)
    )
    match = result["matches"][0]
    assert match["line"] == "ERROR here"
    assert body[match["byte_offset"]:match["byte_offset"] + 5] == b"ERROR"


# --- Jenkins log positions ---------------------------------------------------
#
# /logText/progressiveText sends every lone LF as CRLF, but its start= parameter
# and X-Text-Size count bytes of the raw log. Offsets the tools hand out must be
# raw positions, or a search hit fed to get_build_console_output lands thousands
# of bytes late (one byte per earlier line) and paging skips text.


def jenkins_sends(raw: bytes) -> bytes:
    return re.sub(rb"(?<!\r)\n", b"\r\n", raw)


def fake_progressive_text(raw: bytes):
    """Serve progressiveText like Jenkins: normalized text, raw positions, restart past the end."""
    def respond(req, **kwargs):
        start = int(req.params["start"])
        if start > len(raw):
            start = 0
        body = jenkins_sends(raw[start:])
        resp = MagicMock()
        resp.content = body
        resp.headers = {"X-Text-Size": str(len(raw))}
        resp.iter_content.side_effect = lambda chunk_size=None: (
            body[i : i + 5] for i in range(0, len(body), 5)
        )
        return resp
    return respond


def _read_all_pages(raw: bytes, limit: int) -> list[bytes]:
    pages, offset = [], 0
    for _ in range(1000):
        page = json.loads(get_build_console_output(
            job_name="my-job", build_number=1, offset=offset, limit=limit))
        pages.append(page["output"].encode())
        if not page["has_more"]:
            return pages
        offset = page["next_offset"]
    raise AssertionError("paging never finished")


LF_LOG = b"Started by user\nfetching sources\nbuilding\nERROR: link failed\nFinished: FAILURE\n"
MIXED_LOG = b"Started\r\ngit progress\r\nbuilding\nERROR: link failed\nFinished: FAILURE\n"


def test_search_byte_offset_is_a_jenkins_log_position(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(LF_LOG)
    result = json.loads(search_build_console(
        job_name="my-job", build_number=1, pattern="^ERROR", context_lines=0))
    assert result["matches"][0]["byte_offset"] == LF_LOG.index(b"ERROR")
    assert result["matches"][0]["offset_slack"] == 0
    assert result["offsets_exact"] is True


def test_search_hit_reads_back_at_the_matched_line(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(LF_LOG)
    hit = json.loads(search_build_console(
        job_name="my-job", build_number=1, pattern="^ERROR", context_lines=0))["matches"][0]
    window = json.loads(get_build_console_output(
        job_name="my-job", build_number=1, offset=hit["byte_offset"], limit=200))
    assert window["output"].startswith(hit["line"])


def test_search_offset_errs_early_when_line_endings_mix(mock_client):
    """A raw CRLF and a converted LF look the same, so never point past the line."""
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(MIXED_LOG)
    result = json.loads(search_build_console(
        job_name="my-job", build_number=1, pattern="^ERROR", context_lines=0))
    true_offset = MIXED_LOG.index(b"ERROR")
    raw_crlf_lines = MIXED_LOG.count(b"\r\n")
    assert true_offset - raw_crlf_lines <= result["matches"][0]["byte_offset"] <= true_offset
    assert result["offsets_exact"] is False


# A Windows agent's CRLF lines followed by a Linux controller's [Pipeline] LF lines:
# the error is bounded by the rarer style's line count, not "a few bytes".
WINDOWS_THEN_PIPELINE_LOG = (
    b"".join(b"win step %02d\r\n" % i for i in range(20))
    + b"".join(b"[Pipeline] x %02d\n" % i for i in range(10))
    + b"ERROR: link failed\n"
    + b"".join(b"[Pipeline] y %02d\n" % i for i in range(10))
)


def test_search_reports_how_early_a_mixed_log_offset_can_be(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(WINDOWS_THEN_PIPELINE_LOG)
    hit = json.loads(search_build_console(
        job_name="my-job", build_number=1, pattern="^ERROR", context_lines=0))["matches"][0]
    early_by = WINDOWS_THEN_PIPELINE_LOG.index(b"ERROR") - hit["byte_offset"]
    assert 0 < early_by <= hit["offset_slack"]
    window = json.loads(get_build_console_output(
        job_name="my-job", build_number=1, offset=hit["byte_offset"],
        limit=hit["offset_slack"] + len(hit["line"]) + 2))
    assert hit["line"] in window["output"]


def test_console_pages_join_back_into_the_whole_log(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(LF_LOG)
    pages = _read_all_pages(LF_LOG, limit=7)  # small pages split CRLF pairs too
    assert b"".join(pages) == jenkins_sends(LF_LOG)


def test_console_pages_never_skip_text_when_line_endings_mix(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(MIXED_LOG)
    full = jenkins_sends(MIXED_LOG)
    covered = 0
    for page in _read_all_pages(MIXED_LOG, limit=7):
        start = full.find(page, max(0, covered - len(page)))
        assert 0 <= start <= covered, f"text skipped before {page!r}"
        covered = max(covered, start + len(page))
    assert covered == len(full)


def test_console_pages_never_split_a_multibyte_character(mock_client):
    """A cut inside a UTF-8 sequence showed U+FFFD on both pages and the character on neither."""
    raw = "build → готово ✓\n".encode() * 3
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(raw)
    pages = _read_all_pages(raw, limit=4)
    text = "".join(p.decode() for p in pages)
    assert "\ufffd" not in text
    assert text == jenkins_sends(raw).decode()


def _true_raw_length(raw: bytes, offset: int, page: bytes) -> int:
    """Smallest raw span starting at offset that Jenkins would send as `page` (or longer)."""
    for n in range(len(page) + 1):
        if len(jenkins_sends(raw[offset:offset + n])) >= len(page):
            return n
    return len(page)


def test_console_next_offset_never_passes_the_page_in_raw_positions(mock_client):
    """Stronger than text matching: compare raw positions directly."""
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(MIXED_LOG)
    offset = 0
    while True:
        page = json.loads(get_build_console_output(
            job_name="my-job", build_number=1, offset=offset, limit=5))
        consumed = _true_raw_length(MIXED_LOG, offset, page["output"].encode())
        assert offset < page["next_offset"] <= offset + consumed
        if not page["has_more"]:
            break
        offset = page["next_offset"]


def test_console_offset_at_the_end_is_empty(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(LF_LOG)
    page = json.loads(get_build_console_output(
        job_name="my-job", build_number=1, offset=len(LF_LOG)))
    assert (page["output"], page["next_offset"], page["has_more"]) == ("", len(LF_LOG), False)


def test_console_limit_one_keeps_a_crlf_pair_together_and_advances(mock_client):
    raw = b"a\nb\n"
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(raw)
    page = json.loads(get_build_console_output(job_name="my-job", build_number=1, offset=1, limit=1))
    assert page["output"] == "\r\n"
    assert page["next_offset"] == 2


def test_console_start_between_raw_cr_and_lf(mock_client):
    raw = b"ab\r\ncd\n"
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(raw)
    page = json.loads(get_build_console_output(job_name="my-job", build_number=1, offset=3))
    assert page["next_offset"] == len(raw)
    assert page["has_more"] is False


def test_search_offset_exact_after_an_overlong_line_is_split(mock_client, monkeypatch):
    import mcp_jenkins_client.pagination as pagination
    monkeypatch.setattr(pagination, "MAX_LINE_BYTES", 8)
    raw = b"short\n" + b"x" * 40 + b"\nERROR: after long line\n"
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(raw)
    hit = json.loads(search_build_console(
        job_name="my-job", build_number=1, pattern="^ERROR", context_lines=0))["matches"][0]
    assert hit["byte_offset"] == raw.index(b"ERROR")


def test_console_offset_past_the_end_returns_nothing(mock_client):
    """Jenkins restarts from byte 0 when start is past the end; don't return the log head."""
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = fake_progressive_text(LF_LOG)
    page = json.loads(get_build_console_output(
        job_name="my-job", build_number=1, offset=len(LF_LOG) + 50))
    assert page["output"] == ""
    assert page["has_more"] is False


def test_search_build_console_case_sensitive(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = stream_response(LOG)
    result = json.loads(
        search_build_console(job_name="my-job", build_number=1, pattern="ERROR",
                             ignore_case=False)
    )
    assert result["total_matches"] == 1


def test_search_build_console_caps_matches(mock_client):
    body = b"".join(b"error %d\n" % i for i in range(100))
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = stream_response(body)
    result = json.loads(
        search_build_console(job_name="my-job", build_number=1, pattern="error",
                             max_matches=5, context_lines=0)
    )
    assert result["returned"] == 5
    assert result["total_matches"] == 100
    assert result["truncated"] is True


def test_search_build_console_truncates_long_context_lines(mock_client):
    """Context lines must be clipped too, or one huge line blows the response."""
    body = b"x" * 400_000 + b"\nERROR here\n" + b"y" * 400_000 + b"\n"
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = stream_response(body, chunk=65536)
    result = json.loads(
        search_build_console(job_name="my-job", build_number=1, pattern="ERROR",
                             context_lines=1)
    )
    match = result["matches"][0]
    assert all(len(x) <= 2000 for x in match["before"])
    assert all(len(x) <= 2000 for x in match["after"])


def test_search_build_console_respects_char_budget_with_context(mock_client):
    """A pattern matching every line must not produce an unbounded payload."""
    body = b"".join(b"error %d %s\n" % (i, b"z" * 1900) for i in range(200))
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = stream_response(body, chunk=65536)
    result = json.loads(
        search_build_console(job_name="my-job", build_number=1, pattern="error",
                             max_matches=200, context_lines=5)
    )
    assert len(json.dumps(result)) < 400_000


def test_search_build_console_no_matches(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = stream_response(LOG)
    result = json.loads(
        search_build_console(job_name="my-job", build_number=1, pattern="nope")
    )
    assert result["total_matches"] == 0
    assert result["matches"] == []
    assert result["lines_scanned"] == 8


def test_get_build_env_vars(mock_client):
    mock_client.get_build_env_vars.return_value = {"envMap": {"BUILD_NUMBER": "42"}}
    result = json.loads(get_build_env_vars(job_name="my-job", build_number=42))
    assert result["envMap"]["BUILD_NUMBER"] == "42"


def test_get_build_test_report(mock_client):
    mock_client.get_build_test_report.return_value = {"failCount": 1, "passCount": 99, "skipCount": 0}
    result = json.loads(get_build_test_report(job_name="my-job", build_number=42))
    assert result["passCount"] == 99


# --- stages ----------------------------------------------------------------


STAGES = {
    "stages": [
        {"id": "6", "name": "Build", "status": "SUCCESS", "durationMillis": 5000,
         "_links": {"self": {"href": "/job/x/1/execution/node/6/wfapi/describe"}}},
        {"id": "17", "name": "Test", "status": "FAILED", "durationMillis": 3000,
         "_links": {"self": {"href": "/job/x/1/execution/node/17/wfapi/describe"}}},
    ]
}


def test_get_build_stages(mock_client):
    mock_client.get_build_stages.return_value = STAGES
    result = json.loads(get_build_stages(job_name="my-job", build_number=42))
    assert len(result["stages"]) == 2


def test_get_build_stages_strips_links_by_default(mock_client):
    mock_client.get_build_stages.return_value = STAGES
    result = json.loads(get_build_stages(job_name="my-job", build_number=42))
    assert "_links" not in result["stages"][0]
    assert result["stages"][0]["id"] == "6"


def test_get_build_stages_can_include_links(mock_client):
    mock_client.get_build_stages.return_value = STAGES
    result = json.loads(
        get_build_stages(job_name="my-job", build_number=42, include_links=True)
    )
    assert "_links" in result["stages"][0]


def test_get_stage_log_uses_stage_node_log_when_present(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response(
        {"nodeId": "17", "text": "stage output here", "hasMore": False}
    )
    result = json.loads(
        get_stage_log(job_name="my-job", build_number=1, stage_id="17")
    )
    assert result["output"] == "stage output here"
    assert result["total_size"] == 17
    assert result["steps"] == []


def test_get_stage_log_falls_back_to_step_nodes(mock_client):
    """A stage node's own log is normally empty — output lives on leaf steps."""
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = [
        json_response({"nodeId": "17", "text": "", "hasMore": False}),
        json_response({"stageFlowNodes": [
            {"id": "20", "name": "sh", "status": "SUCCESS"},
            {"id": "21", "name": "sh", "status": "FAILED"},
        ]}),
        json_response({"text": "compiling\n"}),
        json_response({"text": "boom: exit 1\n"}),
    ]
    result = json.loads(
        get_stage_log(job_name="my-job", build_number=1, stage_id="17")
    )
    assert "compiling" in result["output"]
    assert "boom: exit 1" in result["output"]
    assert [s["id"] for s in result["steps"]] == ["20", "21"]
    assert result["steps"][1]["status"] == "FAILED"


def test_get_failed_stage_log_returns_tail_of_first_failed_stage(mock_client):
    mock_client.get_build_stages.return_value = STAGES
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.return_value = json_response(
        {"nodeId": "17", "text": "x" * 500 + "THE ACTUAL ERROR"}
    )
    result = json.loads(
        get_failed_stage_log(job_name="my-job", build_number=1, limit=20)
    )
    assert result["failed_stage"]["id"] == "17"
    assert result["failed_stage"]["name"] == "Test"
    assert result["output"].endswith("THE ACTUAL ERROR")
    assert len(result["output"]) == 20
    assert result["truncated_from_start"] is True


def test_get_failed_stage_log_when_nothing_failed(mock_client):
    mock_client.get_build_stages.return_value = {
        "stages": [{"id": "6", "name": "Build", "status": "SUCCESS"}]
    }
    result = json.loads(get_failed_stage_log(job_name="my-job", build_number=1))
    assert result["failed_stage"] is None
    assert result["stages"][0]["name"] == "Build"


# --- stop / misc -----------------------------------------------------------


def test_stop_build(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    result = json.loads(stop_build(job_name="my-job", build_number=42))
    assert result["result"] is True
    assert result["endpoint"] == "stop"
    assert "/42/stop" in mock_client.jenkins_request.call_args[0][0].url


def test_stop_build_escalates_to_term_then_kill(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = [
        Exception("401 Unauthorized"),
        Exception("404 Not Found"),
        MagicMock(),
    ]
    result = json.loads(stop_build(job_name="my-job", build_number=42))
    assert result["result"] is True
    assert result["endpoint"] == "kill"
    assert [a["endpoint"] for a in result["attempts"]] == ["stop", "term"]


def test_stop_build_reports_hint_when_all_fail(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_client.jenkins_request.side_effect = Exception("401 Unauthorized")
    result = json.loads(stop_build(job_name="my-job", build_number=42))
    assert result["result"] is False
    assert len(result["attempts"]) == 3
    assert "Job/Cancel" in result["hint"] or "curl" in result["hint"]


def test_delete_build(mock_client):
    result = json.loads(delete_build(job_name="my-job", build_number=42))
    assert result["result"] is True
    mock_client.delete_build.assert_called_once_with("my-job", 42)


def test_get_build_artifact(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_response = MagicMock()
    mock_response.content = b'{"key": "value"}'
    mock_response.text = '{"key": "value"}'
    mock_client.jenkins_request.return_value = mock_response
    result = get_build_artifact(job_name="my-job", build_number=42, artifact_path="output.json")
    assert '"key"' in result


def test_get_build_artifact_binary(mock_client):
    mock_client._get_job_folder.return_value = ("", "my-job")
    mock_response = MagicMock()
    mock_response.content = b"\x89PNG\r\n\x1a\n"
    mock_client.jenkins_request.return_value = mock_response
    result = json.loads(get_build_artifact(job_name="my-job", build_number=42, artifact_path="image.png"))
    assert result["encoding"] == "base64"
    assert "content" in result


def test_get_running_builds(mock_client):
    mock_client.get_running_builds.return_value = [
        {"name": "job1", "number": 10, "node": "master"},
        {"name": "job2", "number": 5, "node": "agent1"},
    ]
    result = json.loads(get_running_builds())
    assert len(result["items"]) == 2


def test_get_running_builds_pagination(mock_client):
    mock_client.get_running_builds.return_value = [{"name": f"job{i}", "number": i} for i in range(10)]
    result = json.loads(get_running_builds(offset=2, limit=3))
    assert len(result["items"]) == 3
    assert result["offset"] == 2
    assert result["has_more"] is True
