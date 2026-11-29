# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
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


# --- console output and search ---------------------------------------------
#
# Offsets are positions in the text the tools return, so a search hit read back
# lands exactly on its line whatever Jenkins did to the raw log (CRLF, invalid
# bytes, a non-UTF-8 build charset).


def window(**kwargs):
    return json.loads(get_build_console_output(job_name="my-job", build_number=1, **kwargs))


def find(pattern, **kwargs):
    return json.loads(search_build_console(job_name="my-job", build_number=1, pattern=pattern, **kwargs))


EXACT_LOGS = {  # (raw log, build charset)
    "lf": (b"Started by user\nERROR: one\nbuild \xe2\x86\x92 \xe2\x9c\x93\nERROR: two \xe2\x9c\x93\nFinished\n",
           "utf-8"),
    "crlf": (b"Started by user\r\nERROR: one\r\nbuilding\r\nERROR: two\r\nFinished\r\n", "utf-8"),
    "mixed": (b"Started\r\ngit progress\r\nERROR: one\nbuilding\r\nERROR: two\nFinished\n", "utf-8"),
    "invalid": (b"Started \xff\x80\nERROR: one \xff\x80\nbuilding\nERROR: two\nFinished\n", "utf-8"),
    "cp1251": ("Сборка\nERROR: ошибка один\nготово\nERROR: два\nFinished\n".encode("cp1251"), "cp1251"),
}


@pytest.mark.parametrize("raw, charset", EXACT_LOGS.values(), ids=EXACT_LOGS)
def test_hit_reads_back_exactly_on_its_line(fake, raw, charset):
    fake.raw, fake.charset = raw, charset
    result = find("error", context_lines=0)
    assert result["returned"] == 2
    for m in result["matches"]:
        page = window(offset=m["byte_offset"], limit=len(m["line"].encode()) + 2)
        assert page["output"].startswith(m["line"])


@pytest.mark.parametrize("raw, charset", EXACT_LOGS.values(), ids=EXACT_LOGS)
def test_paging_joins_back_into_the_full_text(fake, raw, charset):
    fake.raw, fake.charset = raw, charset
    pages, offset = [], 0
    for _ in range(1000):
        page = window(offset=offset, limit=7)
        pages.append(page["output"])
        if not page["has_more"]:
            break
        offset = page["next_offset"]
    assert "".join(pages) == fake.sends(fake.raw).decode("utf-8", "replace")


def test_window_with_limit(fake):
    fake.raw = b"a" * 500
    page = window(limit=100)
    assert (len(page["output"]), page["next_offset"], page["total_size"]) == (100, 100, 500)
    assert page["has_more"] is True


def test_window_clamps_oversized_limit(fake, mock_client):
    fake.raw = b"a" * 200_000
    page = window(limit=500_000)
    assert len(page["output"]) == 100_000
    assert "capped" in page["note"]
    mock_client.get_build_console_output.assert_not_called()  # /consoleText sends the whole log


def test_window_has_more_while_the_build_runs(fake):
    fake.raw, fake.running = b"a\n", True
    page = window()
    assert (page["output"], page["next_offset"]) == ("a\r\n", 3)
    assert page["has_more"] is True


def test_empty_log(fake):
    fake.raw = b""
    result = find("error")
    assert (result["matches"], result["total_matches"], result["next_offset"]) == ([], 0, 0)
    assert result["scanned_all"] is True
    page = window()
    assert (page["output"], page["next_offset"], page["total_size"]) == ("", 0, 0)
    assert page["has_more"] is False


def test_log_without_trailing_newline(fake):
    fake.raw = b"first\nERROR: last"
    result = find("error")
    [m] = result["matches"]
    assert (m["line"], m["line_number"], m["before"]) == ("ERROR: last", 2, ["first"])
    assert result["scanned_all"] is True
    assert result["next_offset"] == len(fake.sends(fake.raw))
    page = window(offset=m["byte_offset"])
    assert (page["output"], page["has_more"]) == ("ERROR: last", False)


def test_offsets_past_the_end_negative_and_mid_line(fake):
    fake.raw = b"ERROR: one\nok\nERROR: two\n"
    end = len(fake.sends(fake.raw))
    # past the end of a finished log: nothing (Jenkins itself would restart from 0)
    assert (window(offset=end + 10)["output"], window(offset=end + 10)["has_more"]) == ("", False)
    assert find("error", from_offset=end + 10)["matches"] == []
    # negative: from the start
    assert (window(offset=-5, limit=5)["output"], window(offset=-5)["offset"]) == ("ERROR", 0)
    assert [m["line_number"] for m in find("error", from_offset=-5)["matches"]] == [1, 3]
    # mid-line: a window reads from exactly there, a search starts at the next line
    assert window(offset=3, limit=3)["output"] == "OR:"
    assert [m["line_number"] for m in find("error", from_offset=3)["matches"]] == [3]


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
