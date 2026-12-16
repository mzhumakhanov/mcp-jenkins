# SPDX-FileCopyrightText: 2026 mcp-jenkins-client contributors
# SPDX-License-Identifier: MIT

"""One server for many users. What must never happen: a call with, or an answer for, another user."""

import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time

import anyio
import httpx
import pytest

import mcp_jenkins_client.server as server_module
import mcp_jenkins_client.tools  # noqa: F401  (registers every tool)
from mcp_jenkins_client import http_mode
from mcp_jenkins_client.config import ServerSettings
from mcp_jenkins_client.http_mode import Caller, ClientStore, caller_of

from http_helpers import JenkinsServer, Mcp, token_of, wait_until

NO_CREDENTIALS = "No Jenkins credentials in this request"


class Records(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.lines = []

    def emit(self, record):
        self.lines.append(logging.Formatter().format(record))


@pytest.fixture(scope="module")
def logged():
    """Everything any library logs while this module's tests run, at the chattiest level."""
    records, root = Records(), logging.getLogger()
    level = root.level
    root.addHandler(records)
    root.setLevel(logging.DEBUG)
    yield records.lines
    root.removeHandler(records)
    root.setLevel(level)


@pytest.fixture
def jenkins():
    fake = JenkinsServer()
    yield fake
    fake.close()


@pytest.fixture
def url(jenkins, logged, monkeypatch):
    for name in ("JENKINS_USERNAME", "JENKINS_API_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JENKINS_URL", jenkins.url)
    monkeypatch.setenv("JENKINS_RETRIES", "0")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    settings = ServerSettings(mcp_port=port, mcp_allowed_hosts=f"127.0.0.1:{port}")
    server = http_mode.make_server(server_module.mcp, settings)
    thread = threading.Thread(target=anyio.run, args=(http_mode.run, server))
    thread.start()
    assert wait_until(lambda: server.started)
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(10)
    server_module._clients = None
    assert not thread.is_alive()


def whoami(client: Mcp) -> str:
    return json.loads(client.text("get_whoami"))["fullName"]


def test_two_users_at_the_same_time(url, jenkins):
    start, answers = threading.Barrier(50), []

    def one(user, client):
        start.wait()
        answers.append((user, whoami(client)))

    clients = {user: Mcp(url, user).open() for user in ("alice", "bob")}
    threads = [threading.Thread(target=one, args=(user, clients[user])) for user in ("alice", "bob") * 25]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(answers) == 50 and all(asked == got for asked, got in answers)
    assert sorted(user for _, path, user in jenkins.seen if path.startswith("/me/")) == ["alice"] * 25 + ["bob"] * 25


@pytest.mark.parametrize("headers", [
    {}, {"X-Jenkins-Username": "bob"}, {"X-Jenkins-Token": "sekret-bob"},
    {"X-Jenkins-Username": "", "X-Jenkins-Token": "sekret-bob"},
    {"X-Jenkins-Username": "{{JENKINS_USERNAME}}", "X-Jenkins-Token": "{{JENKINS_API_TOKEN}}"},
    {"X-Jenkins-Username": "bob", "X-Jenkins-Token": "{{JENKINS_API_TOKEN}}"},
])
def test_no_credentials_after_a_call_with_them(url, jenkins, headers):
    assert whoami(Mcp(url, "alice").open()) == "alice"
    before = len(jenkins.seen)
    _, message = Mcp(url, headers=headers).open().call("get_whoami")
    assert message["result"]["isError"] is True
    assert NO_CREDENTIALS in message["result"]["content"][0]["text"]
    assert len(jenkins.seen) == before


def test_another_user_on_my_session_gets_404(url, jenkins):
    alice = Mcp(url, "alice").open()
    first = []
    running = threading.Thread(target=lambda: first.append(alice.call(
        "wait_for_build", {"job_name": "my-job", "build_number": 1, "timeout_seconds": 2,
                           "poll_interval_seconds": 1}, id=7)))
    running.start()
    assert wait_until(lambda: jenkins.users("/job/my-job/1/"))
    for headers in (Mcp(url, "bob").headers, {}, {**alice.headers, "X-Jenkins-Token": "sekret-other"}):
        for tool, arguments in (("get_whoami", {}), ("build_job", {"job_name": "my-job"})):
            status, message = Mcp(url, headers=headers).call(tool, arguments, id=7, session=alice.session)
            assert (status, message) == (404, None)
    running.join()
    assert json.loads(first[0][1]["result"]["content"][0]["text"])["timed_out"] is True
    assert jenkins.users() == {"alice"}
    assert not any(method == "POST" for method, *_ in jenkins.seen)


def test_credentials_on_an_anonymous_session_get_404(url, jenkins):
    nobody = Mcp(url).open()
    assert Mcp(url, "bob").call("get_whoami", session=nobody.session) == (404, None)
    assert jenkins.seen == []


def test_changed_token_is_used_at_once(url, jenkins):
    old = Mcp(url, headers={"X-Jenkins-Username": "alice", "X-Jenkins-Token": "sekret-old"}).open()
    assert "fullName" not in old.text("get_whoami")
    assert whoami(Mcp(url, "alice").open()) == "alice"


def test_tools_list_without_credentials(url, jenkins):
    _, message = Mcp(url).open().request("tools/list")
    assert len(message["result"]["tools"]) == 54
    assert jenkins.seen == []


def test_wrong_host_header_is_refused(url):
    client = Mcp(url, "alice")
    client.headers = {**client.headers, "Host": "evil.example.com"}
    with pytest.raises(httpx.HTTPStatusError, match="421"):
        client.open()


def test_health_needs_nothing(url, jenkins):
    jenkins.close()
    answer = httpx.get(url.replace("/mcp", "/health"), headers={"Host": "localhost"})
    assert (answer.status_code, answer.text) == (200, "ok")


def test_sixty_waiting_calls_do_not_block_the_next(url, jenkins):
    waiting = [threading.Thread(target=Mcp(url, f"user{i}").open().call, args=("wait_for_build", {
        "job_name": "my-job", "build_number": 1, "timeout_seconds": 6, "poll_interval_seconds": 5}))
        for i in range(60)]
    for thread in waiting:
        thread.start()
    assert wait_until(lambda: len(jenkins.users("/job/my-job/1/")) == 60)
    client = Mcp(url, "alice").open()
    started = time.monotonic()
    assert whoami(client) == "alice"
    assert time.monotonic() - started < 2
    for thread in waiting:
        thread.join()


def test_errors_and_logs_never_carry_a_token(url, jenkins, logged, capfd):
    client = Mcp(url, "alice").open()
    texts = [client.text("get_whoami"), client.text("get_job_info", {"job_name": "nope"}),
             Mcp(url, headers={"X-Jenkins-Username": "alice", "X-Jenkins-Token": "sekret-wrong"}).open().text("get_whoami")]
    jenkins.close()
    texts.append(client.text("get_whoami"))
    out, err = capfd.readouterr()
    assert logged and "sekret" not in "\n".join([*texts, *logged, out, err])


@pytest.mark.parametrize("name", ["JENKINS_USERNAME", "JENKINS_API_TOKEN"])
def test_refuses_to_start_with_a_user_in_the_environment(name):
    environment = {"PATH": os.environ["PATH"], "MCP_TRANSPORT": "http", "JENKINS_URL": "http://jenkins.example.com",
                   name: "sekret-env"}
    result = subprocess.run([sys.executable, "-c", "from mcp_jenkins_client.server import main; main()"],
                            env=environment, capture_output=True, text=True, timeout=20)
    assert result.returncode == 2
    assert name in result.stderr and "sekret-env" not in result.stderr


def test_unknown_transport_is_refused():
    result = subprocess.run([sys.executable, "-c", "from mcp_jenkins_client.server import main; main()"],
                            env={"PATH": os.environ["PATH"], "MCP_TRANSPORT": "htpp"},
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 2 and "MCP_TRANSPORT" in result.stderr


# --- the parts

def test_caller_key_separates_username_and_token():
    assert Caller("ab", "c").key != Caller("a", "bc").key
    assert Caller("a", "b").key == Caller("a", "b").key
    assert "sekret" not in repr(Caller("a", "sekret"))


def test_caller_of_reads_headers():
    assert caller_of({"x-jenkins-username": " alice ", "x-jenkins-token": token_of("alice")}) == Caller(
        "alice", token_of("alice"))


def test_store_keeps_one_client_per_caller_and_drops_idle_ones():
    now, built = [0.0], []
    store = ClientStore(lambda caller: built.append(caller) or object(), idle_seconds=900, limit=2, clock=lambda: now[0])
    alice, bob, carol = Caller("a", "1"), Caller("b", "1"), Caller("c", "1")
    first = store.get(alice)
    assert store.get(alice) is first
    now[0] = 899
    assert store.get(alice) is first  # used again: the idle time starts anew
    now[0] = 1798
    store.sweep()
    assert store.get(alice) is first
    now[0] = 1798 + 901
    store.sweep()
    assert len(store) == 0
    again = store.get(alice)
    assert again is not first
    store.get(bob)
    store.get(alice)
    store.get(carol)  # over the limit: bob was idle longest
    assert store.get(alice) is again
    assert [c.username for c in built] == ["a", "a", "b", "c"]


def test_dropped_client_finishes_its_call(url, jenkins):
    client, answers = Mcp(url, "alice").open(), []
    call = threading.Thread(target=lambda: answers.append(client.text("wait_for_build", {
        "job_name": "my-job", "build_number": 1, "timeout_seconds": 2, "poll_interval_seconds": 1})))
    call.start()
    assert wait_until(lambda: jenkins.users("/job/my-job/1/"))
    server_module._clients.drop_all()
    call.join()
    assert json.loads(answers[0])["timed_out"] is True


# --- logs, artifacts, cancel

LOG = b"".join(b"line %d of the log\n" % i for i in range(20_000))


def console(client: Mcp, build: int = 2, offset: int = 0) -> str:
    text = client.text("get_build_console_output", {"job_name": "my-job", "build_number": build, "offset": offset})
    return json.loads(text)["output"] if text.startswith("{") else text


def downloads(jenkins) -> list[str]:
    return [user for _, path, user in jenkins.seen if "/logText/" in path]


def test_each_user_downloads_with_their_own_token(url, jenkins):
    jenkins.logs[2], jenkins.gate = LOG, threading.Event()
    answers = {}
    readers = [threading.Thread(target=lambda user=user: answers.update({user: Mcp(url, user).open().text(
        "search_build_console", {"job_name": "my-job", "build_number": 2, "pattern": "line 19999 "})}))
        for user in ("alice", "bob")]
    for reader in readers:
        reader.start()
    assert wait_until(lambda: len(downloads(jenkins)) == 2)  # both run at the same time
    jenkins.gate.set()
    for reader in readers:
        reader.join()
    assert sorted(downloads(jenkins)) == ["alice", "bob"]
    for user in ("alice", "bob"):
        [match] = json.loads(answers[user])["matches"]
        assert match["line"] == "line 19999 of the log"
        assert match["line_number"] == 20_000


def test_a_failed_download_stays_with_its_user(url, jenkins):
    jenkins.logs[2], jenkins.gate, jenkins.fail_for = LOG, threading.Event(), {"alice"}
    answers = {}
    readers = [threading.Thread(target=lambda user=user: answers.update({user: Mcp(url, user).open().call(
        "search_build_console", {"job_name": "my-job", "build_number": 2, "pattern": "line 19999 "})[1]["result"]}))
        for user in ("alice", "bob")]
    for reader in readers:
        reader.start()
    assert wait_until(lambda: len(downloads(jenkins)) == 2)
    jenkins.gate.set()
    for reader in readers:
        reader.join()
    assert answers["alice"]["isError"] is True
    assert json.loads(answers["bob"]["content"][0]["text"])["total_matches"] == 1


def test_a_saved_copy_is_shared_after_an_access_check(url, jenkins):
    jenkins.logs[2], jenkins.hidden = LOG, {"carol"}
    first = console(Mcp(url, "alice").open())
    assert wait_until(lambda: downloads(jenkins) == ["alice"])
    time.sleep(0.3)  # the copy is saved after the answer
    console(Mcp(url, "alice").open(), offset=len(LOG) - 100)
    jenkins.seen.clear()
    assert console(Mcp(url, "bob").open()) == first
    assert downloads(jenkins) == []
    assert jenkins.users("/job/my-job/2/api/json") == {"bob"}
    refused = console(Mcp(url, "carol").open())
    assert "line 1 " not in refused and "line 1 " in first


@pytest.mark.parametrize("sends_length", [True, False])
def test_artifact_over_5_mib_is_refused_before_loading(url, jenkins, sends_length):
    jenkins.files = {"big.bin": (b"\xff" * (64 << 20), sends_length), "ok.bin": (b"\xff" * (5 << 20), sends_length)}
    client = Mcp(url, "alice").open()
    arguments = {"job_name": "my-job", "build_number": 1, "artifact_path": "big.bin"}
    _, message = client.call("get_build_artifact", arguments)
    assert message["result"]["isError"] is True
    assert "larger than 5 MiB" in message["result"]["content"][0]["text"]
    time.sleep(0.2)
    assert jenkins.sent < 16 << 20  # it hung up early
    assert json.loads(client.text("get_build_artifact", {**arguments, "artifact_path": "ok.bin"}))["encoding"] == "base64"


def test_text_artifact_keeps_its_characters(url, jenkins):
    jenkins.files = {"report.txt": ("ошибка é\n".encode(), True)}
    assert Mcp(url, "alice").open().text("get_build_artifact", {
        "job_name": "my-job", "build_number": 1, "artifact_path": "report.txt"}) == "ошибка é\n"


def test_cancelled_call_is_answered_and_ends(url, jenkins):
    """Over HTTP the answer closes the request; unanswered, every cancelled call kept one open."""
    alice, done = Mcp(url, "alice").open(), []
    call = threading.Thread(target=lambda: done.append(alice.call("wait_for_build", {
        "job_name": "my-job", "build_number": 1, "timeout_seconds": 30, "poll_interval_seconds": 1}, id=9)))
    call.start()
    assert wait_until(lambda: jenkins.users("/job/my-job/1/"))
    assert Mcp(url, "alice").post({"method": "notifications/cancelled", "params": {"requestId": 9}},
                                  session=alice.session).status_code == 202
    call.join(3)
    assert not call.is_alive()
    time.sleep(1.5)  # a poll that was already due
    polls = len(jenkins.seen)
    time.sleep(2.5)
    assert len(jenkins.seen) == polls
    assert whoami(alice) == "alice"  # the session lives on


def test_two_downloads_of_one_log_leave_one_whole_copy(url, jenkins):
    """bob needs only the start and stops early: his short copy must never replace alice's whole one."""
    alice, bob, carol = (Mcp(url, user).open() for user in ("alice", "bob", "carol"))
    for build in range(2, 8):
        jenkins.logs[build], jenkins.gate = LOG, threading.Event()
        whole = threading.Thread(target=alice.text, args=("search_build_console", {
            "job_name": "my-job", "build_number": build, "pattern": "line 19999 "}))
        whole.start()
        start = threading.Thread(target=console, args=(bob, build))
        start.start()
        assert wait_until(lambda: len([p for _, p, _ in jenkins.seen if f"/{build}/logText/" in p]) == 2)
        jenkins.gate.set()
        whole.join()
        start.join()
        time.sleep(0.2)  # copies are saved after the answer
        jenkins.seen.clear()
        assert "line 19999 of the log" in console(carol, build, len(LOG) - 50)
        assert downloads(jenkins) == []


def test_four_artifacts_at_a_time(url, jenkins):
    jenkins.files = {"a.txt": (b"x", True)}
    clients = [Mcp(url, f"user{i}").open() for i in range(10)]
    calls = [threading.Thread(target=client.text, args=("get_build_artifact", {
        "job_name": "my-job", "build_number": 1, "artifact_path": "a.txt"})) for client in clients]
    for call in calls:
        call.start()
    for call in calls:
        call.join()
    assert jenkins.most_sending == 4


@pytest.mark.parametrize("sends_length", [True, False])
def test_large_answers_are_refused_before_loading(url, jenkins, sends_length):
    """A test report of 40 MB took 575 MB: one call could end everybody's."""
    report = json.dumps({"suites": ["x" * 1000] * 40_000}).encode()
    jenkins.files = {"report": (report, sends_length), "small": (b'{"suites": []}', sends_length)}
    client = Mcp(url, "alice").open()
    _, message = client.call("get_build_test_report", {"job_name": "my-job", "build_number": 1})
    assert message["result"]["isError"] is True
    assert "larger than 8 MiB" in message["result"]["content"][0]["text"]
    time.sleep(0.2)
    assert jenkins.sent < 16 << 20
    jenkins.files["report"] = jenkins.files["small"]
    assert json.loads(client.text("get_build_test_report", {"job_name": "my-job", "build_number": 1})) == {"suites": []}
