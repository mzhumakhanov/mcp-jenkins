# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

import json
from unittest.mock import MagicMock
from mcp_jenkins_client.tools.jobs import (
    list_jobs,
    search_jobs,
    get_job_info,
    get_job_config,
    create_job,
    reconfig_job,
    copy_job,
    rename_job,
    delete_job,
    enable_job,
    disable_job,
    job_exists,
    create_folder,
    set_next_build_number,
)


def test_list_jobs_default(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({
        "jobs": [
            {"name": "job1", "url": "http://j/job/job1", "color": "blue", "fullName": "job1"},
        ]
    })
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(list_jobs())
    assert len(result["items"]) == 1
    assert result["items"][0]["name"] == "job1"
    assert result["offset"] == 0
    assert result["limit"] == 50


def test_list_jobs_with_folder(mock_client):
    mock_response = MagicMock()
    mock_response.text = json.dumps({"jobs": []})
    mock_client.jenkins_request.return_value = mock_response

    result = json.loads(list_jobs(folder_path="my-folder"))
    call_args = mock_client.jenkins_request.call_args
    prepared = call_args[0][0]
    assert "job/my-folder/api/json" in prepared.url


def test_list_jobs_recursive(mock_client):
    mock_client.get_all_jobs.return_value = [
        {"name": f"job{i}", "fullname": f"job{i}"} for i in range(10)
    ]
    result = json.loads(list_jobs(recursive=True, offset=2, limit=3))
    assert len(result["items"]) == 3
    assert result["offset"] == 2
    assert result["has_more"] is True


def test_get_job_info(mock_client):
    mock_client.get_job_info.return_value = {
        "name": "my-job",
        "color": "blue",
        "lastBuild": {"number": 42},
    }
    result = json.loads(get_job_info(job_name="my-job"))
    assert result["name"] == "my-job"
    mock_client.get_job_info.assert_called_once_with("my-job")


def test_get_job_config(mock_client):
    mock_client.get_job_config.return_value = "<project><description>test</description></project>"
    result = get_job_config(job_name="my-job")
    assert "<project>" in result
    mock_client.get_job_config.assert_called_once_with("my-job")


def test_create_job(mock_client):
    config = "<project></project>"
    result = json.loads(create_job(job_name="new-job", config_xml=config))
    assert result["result"] is True
    mock_client.create_job.assert_called_once_with("new-job", config)


def test_reconfig_job(mock_client):
    config = "<project><description>updated</description></project>"
    result = json.loads(reconfig_job(job_name="my-job", config_xml=config))
    assert result["result"] is True
    mock_client.reconfig_job.assert_called_once_with("my-job", config)


def test_copy_job(mock_client):
    result = json.loads(copy_job(from_name="job-a", to_name="job-b"))
    assert result["result"] is True
    mock_client.copy_job.assert_called_once_with("job-a", "job-b")


def test_rename_job(mock_client):
    result = json.loads(rename_job(from_name="old-name", to_name="new-name"))
    assert result["result"] is True
    mock_client.rename_job.assert_called_once_with("old-name", "new-name")


def test_delete_job(mock_client):
    result = json.loads(delete_job(job_name="my-job"))
    assert result["result"] is True
    mock_client.delete_job.assert_called_once_with("my-job")


def test_enable_job(mock_client):
    result = json.loads(enable_job(job_name="my-job"))
    assert result["result"] is True
    mock_client.enable_job.assert_called_once_with("my-job")


def test_disable_job(mock_client):
    result = json.loads(disable_job(job_name="my-job"))
    assert result["result"] is True
    mock_client.disable_job.assert_called_once_with("my-job")


def test_job_exists_true(mock_client):
    mock_client.job_exists.return_value = True
    result = json.loads(job_exists(job_name="my-job"))
    assert result["exists"] is True


def test_job_exists_false(mock_client):
    mock_client.job_exists.return_value = False
    result = json.loads(job_exists(job_name="nope"))
    assert result["exists"] is False


def test_create_folder(mock_client):
    result = json.loads(create_folder(folder_name="my-folder"))
    assert result["result"] is True
    mock_client.create_folder.assert_called_once_with("my-folder")


def test_set_next_build_number(mock_client):
    result = json.loads(set_next_build_number(job_name="my-job", number=100))
    assert result["result"] is True
    mock_client.set_next_build_number.assert_called_once_with("my-job", 100)


def test_search_jobs(mock_client):
    mock_client.get_all_jobs.return_value = [
        {"name": "deploy-prod", "url": "http://j/job/deploy-prod", "color": "blue", "fullname": "deploy-prod"},
        {"name": "deploy-staging", "url": "http://j/job/deploy-staging", "color": "blue", "fullname": "deploy-staging"},
        {"name": "build-main", "url": "http://j/job/build-main", "color": "red", "fullname": "build-main"},
        {"name": "test-suite", "url": "http://j/job/test-suite", "color": "blue", "fullname": "test-suite"},
    ]
    result = json.loads(search_jobs(pattern="deploy"))
    assert result["total_matches"] == 2
    assert len(result["items"]) == 2
    assert result["items"][0]["name"] == "deploy-prod"
    assert result["items"][1]["name"] == "deploy-staging"


def test_search_jobs_case_insensitive(mock_client):
    mock_client.get_all_jobs.return_value = [
        {"name": "Deploy-Prod", "url": "http://j/job/Deploy-Prod", "color": "blue", "fullname": "Deploy-Prod"},
        {"name": "build-main", "url": "http://j/job/build-main", "color": "blue", "fullname": "build-main"},
    ]
    result = json.loads(search_jobs(pattern="deploy"))
    assert result["total_matches"] == 1
    assert result["items"][0]["name"] == "Deploy-Prod"


def test_search_jobs_regex(mock_client):
    mock_client.get_all_jobs.return_value = [
        {"name": "release-v1.0", "url": "http://j/1", "color": "blue", "fullname": "release-v1.0"},
        {"name": "release-v2.0", "url": "http://j/2", "color": "blue", "fullname": "release-v2.0"},
        {"name": "build-release", "url": "http://j/3", "color": "blue", "fullname": "build-release"},
    ]
    result = json.loads(search_jobs(pattern="^release"))
    assert result["total_matches"] == 2


def test_search_jobs_pagination(mock_client):
    mock_client.get_all_jobs.return_value = [
        {"name": f"job-{i}", "url": f"http://j/{i}", "color": "blue", "fullname": f"job-{i}"}
        for i in range(20)
    ]
    result = json.loads(search_jobs(pattern="job", offset=5, limit=3))
    assert len(result["items"]) == 3
    assert result["offset"] == 5
    assert result["total_matches"] == 20
    assert result["has_more"] is True


def test_search_jobs_no_matches(mock_client):
    mock_client.get_all_jobs.return_value = [
        {"name": "build-main", "url": "http://j/1", "color": "blue", "fullname": "build-main"},
    ]
    result = json.loads(search_jobs(pattern="nonexistent"))
    assert result["total_matches"] == 0
    assert len(result["items"]) == 0
    assert result["has_more"] is False
