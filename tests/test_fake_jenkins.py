# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import jenkins
import pytest
import requests

from mcp_jenkins_client.pagination import build_url

BASE = "http://jenkins.example.com/job/my-job/1"


def _log(client, start):
    req = requests.Request("GET", f"{BASE}/logText/progressiveText", params={"start": start})
    return client.jenkins_request(req, stream=True)


def test_sends_lf_as_crlf_and_keeps_crlf(fake):
    assert fake.sends(b"a\nb\r\n") == b"a\r\nb\r\n"


def test_orphan_bytes_become_replacement_characters(fake):
    assert fake.sends("✓".encode()[1:]) == "��".encode()


def test_cp1251_is_reencoded(fake):
    fake.charset = "cp1251"
    assert fake.sends("я\n".encode("cp1251")) == "я\r\n".encode()


def test_start_past_end_restarts_from_zero(fake, mock_client):
    fake.raw = b"abc\n"
    resp = _log(mock_client, 999)
    assert b"".join(resp.iter_content()) == b"abc\r\n"
    assert resp.headers["X-Text-Size"] == "4"
    assert fake.starts == [999]


def test_running_build_sets_more_data(fake, mock_client):
    fake.raw = b"x"
    assert "X-More-Data" not in _log(mock_client, 0).headers
    fake.running = True
    assert _log(mock_client, 0).headers["X-More-Data"] == "true"


def test_framing_chunking_and_counters(fake, mock_client):
    fake.raw = b"abcdef"
    fake.chunk_size = 4
    resp = _log(mock_client, 0)
    assert "Transfer-Encoding" in resp.headers
    assert list(resp.iter_content()) == [b"abcd", b"ef"]
    resp.close()
    assert (fake.bytes_sent, fake.closed) == (6, 1)
    fake.framing = "length"
    assert _log(mock_client, 0).headers["Content-Length"] == "6"
    fake.framing = "close"
    assert _log(mock_client, 0).headers.keys() == {"X-Text-Size"}


def test_fail_after_raises_mid_stream(fake, mock_client):
    fake.raw = b"abcdef"
    fake.chunk_size = 2
    fake.fail_after = 2
    got = []
    try:
        for chunk in _log(mock_client, 0).iter_content():
            got.append(chunk)
    except requests.exceptions.ChunkedEncodingError:
        pass
    else:
        raise AssertionError("no error")
    assert got == [b"ab"]


def test_timestamp_and_deleted(fake, mock_client):
    req = requests.Request("GET", f"{BASE}/api/json", params={"tree": "timestamp"})
    assert mock_client.jenkins_request(req).json() == {"timestamp": 1_700_000_000_000}
    fake.deleted = True
    with pytest.raises(jenkins.NotFoundException):
        mock_client.jenkins_request(req)


def test_job_folder_dispatch(fake, mock_client):
    assert build_url("a/b", 3, "api/json") == "http://jenkins.example.com/job/a/job/b/3/api/json"
