# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json

import pytest
from unittest.mock import MagicMock
from mcp_jenkins_client.pagination import (
    log_position_slack,
    log_positions_exact,
    to_log_position,
    paginated_request,
    build_job_url_path,
    job_url,
    build_url,
    fetch_console_chunk,
    iter_console_lines,
)


def folder_split(name):
    """Same split python-jenkins' _get_job_folder does."""
    parts = name.split("/")
    folder = ("job/" + "/job/".join(parts[:-1]) + "/") if len(parts) > 1 else ""
    return folder, parts[-1]


def test_job_url_simple(mock_client):
    mock_client._get_job_folder.side_effect = folder_split
    assert job_url("my-job") == "http://jenkins.example.com/job/my-job"


def test_job_url_nested_folders(mock_client):
    mock_client._get_job_folder.side_effect = folder_split
    assert job_url("folder/sub/my-app") == (
        "http://jenkins.example.com/job/folder/job/sub/job/my-app"
    )


def test_job_url_multibranch_double_encodes_slash(mock_client):
    """A branch name arrives as %2F and must reach Jenkins as %252F."""
    mock_client._get_job_folder.side_effect = folder_split
    url = job_url("folder/sub/my-app/multibranch/feature%2FTICKET-123")
    assert url.endswith("/job/multibranch/job/feature%252FTICKET-123")


def test_job_url_handles_server_without_trailing_slash(mock_client):
    mock_client.server = "http://jenkins.example.com"
    mock_client._get_job_folder.side_effect = folder_split
    assert job_url("my-job") == "http://jenkins.example.com/job/my-job"


def test_job_url_handles_server_with_trailing_slash(mock_client):
    mock_client.server = "http://jenkins.example.com/"
    mock_client._get_job_folder.side_effect = folder_split
    assert job_url("my-job") == "http://jenkins.example.com/job/my-job"


def test_build_url_appends_suffix(mock_client):
    mock_client._get_job_folder.side_effect = folder_split
    assert build_url("my-job", 42, "logText/progressiveText") == (
        "http://jenkins.example.com/job/my-job/42/logText/progressiveText"
    )


def test_build_url_without_suffix(mock_client):
    mock_client._get_job_folder.side_effect = folder_split
    assert build_url("my-job", 42) == "http://jenkins.example.com/job/my-job/42"


def test_fetch_console_chunk_reads_size_header(mock_client):
    mock_client._get_job_folder.side_effect = folder_split
    resp = MagicMock()
    resp.content = b"tail bytes"
    resp.headers = {"X-Text-Size": "162880000", "X-More-Data": "true"}
    mock_client.jenkins_request.return_value = resp

    data, total, more = fetch_console_chunk("my-job", 1, start=162_879_990)
    assert data == b"tail bytes"
    assert total == 162_880_000
    assert more is True
    assert mock_client.jenkins_request.call_args[0][0].params["start"] == 162_879_990


def test_fetch_console_chunk_falls_back_when_header_missing(mock_client):
    mock_client._get_job_folder.side_effect = folder_split
    resp = MagicMock()
    resp.content = b"abcde"
    resp.headers = {}
    mock_client.jenkins_request.return_value = resp

    _, total, more = fetch_console_chunk("my-job", 1, start=10)
    assert total == 15
    assert more is False


def test_iter_console_lines_tracks_exact_byte_offsets(mock_client):
    mock_client._get_job_folder.side_effect = folder_split
    body = b"alpha\nbeta\r\ngamma\n"
    resp = MagicMock()
    resp.iter_content.side_effect = lambda chunk_size=None: (
        body[i : i + 3] for i in range(0, len(body), 3)
    )
    mock_client.jenkins_request.return_value = resp

    lines = list(iter_console_lines("my-job", 1))
    assert [t for _, _, t, _ in lines] == ["alpha", "beta", "gamma"]
    for _, offset, text, _ in lines:
        assert body[offset : offset + len(text)] == text.encode()


def test_iter_console_lines_yields_trailing_unterminated_line(mock_client):
    mock_client._get_job_folder.side_effect = folder_split
    body = b"first\nno trailing newline"
    resp = MagicMock()
    resp.iter_content.side_effect = lambda chunk_size=None: iter([body])
    mock_client.jenkins_request.return_value = resp

    lines = list(iter_console_lines("my-job", 1))
    assert [t for _, _, t, _ in lines] == ["first", "no trailing newline"]


def test_iter_console_lines_bounds_memory_on_newlineless_log(mock_client):
    """Conan/pip progress output uses bare \\r — a log can run megabytes without \\n."""
    mock_client._get_job_folder.side_effect = folder_split
    body = b"A" * 200_000
    resp = MagicMock()
    resp.iter_content.side_effect = lambda chunk_size=None: (
        body[i : i + 4096] for i in range(0, len(body), 4096)
    )
    mock_client.jenkins_request.return_value = resp

    lines = list(iter_console_lines("my-job", 1))
    assert len(lines) > 1, "a 200KB newline-less log must be split, not buffered whole"
    assert all(len(t) <= 65536 for _, _, t, _ in lines)
    assert sum(len(t) for _, _, t, _ in lines) == 200_000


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
    req = call_args[0][0]
    assert "job/my-job/api/json" in req.url
    assert "builds[number,result]{5,25}" in req.params["tree"]



# Raw-position conversion, hand-checked. Totals: sent bytes, raw bytes, CRLFs sent.
# "a\nbb\nc\n" (LF only)      -> sent "a\r\nbb\r\nc\r\n": sent 12, raw 9, crlf 3, added 3
# "a\r\nbb\r\nc\r\n" (CRLF)  -> sent unchanged:          sent 12, raw 12, crlf 3, added 0
# "a\r\nbb\nc\n" (mixed)     -> sent "a\r\nbb\r\nc\r\n": sent 12, raw 10, crlf 3, added 2
@pytest.mark.parametrize("sent_offset, crlf_before, totals, want_pos, want_slack", [
    (7, 2, (12, 9, 3), 5, 0),    # LF only: "c" sits at raw 5, exact
    (7, 2, (12, 12, 3), 7, 0),   # CRLF only: identity
    (7, 2, (12, 10, 3), 5, 1),   # mixed: "c" is at raw 6; estimate 5, at most 1 early
    (0, 0, (12, 10, 3), 0, 0),   # start of the log is always exact
])
def test_log_position_conversion(sent_offset, crlf_before, totals, want_pos, want_slack):
    sent, raw, crlf = totals
    assert to_log_position(sent_offset, crlf_before, sent, raw) == want_pos
    assert log_position_slack(crlf_before, sent, raw, crlf) == want_slack


@pytest.mark.parametrize("totals, exact", [
    ((12, 9, 3), True), ((12, 12, 3), True), ((12, 10, 3), False), ((0, 0, 0), True),
])
def test_log_positions_exact(totals, exact):
    assert log_positions_exact(*totals) is exact
