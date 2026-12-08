"""Unit tests for action tools: confirm gate, readiness wait, audit log."""

import json
from types import SimpleNamespace

import pytest

import actions
import docker_ops
from test_docker_ops import FakeClient, FakeContainer


class ActionContainer(FakeContainer):
    """Fake container that records restarts and exec calls."""

    def __init__(self, *a, ready_after=0, exec_code=0, **kw):
        super().__init__(*a, **kw)
        self.restarts = 0
        self.execs = []
        self.reloads = 0
        self._ready_after = ready_after
        self._exec_code = exec_code

    def restart(self, timeout=10):
        self.restarts += 1
        self.status = "restarting"

    def reload(self):
        self.reloads += 1
        if self.reloads > self._ready_after:
            self.status = "running"

    def exec_run(self, cmd):
        self.execs.append(cmd)
        return SimpleNamespace(exit_code=self._exec_code, output=b"done")


def web(**kw):
    return ActionContainer("proj-web-1", "web",
                           ports={"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5000"}]}, **kw)


def db(**kw):
    return ActionContainer("proj-db-1", "db", status="exited", **kw)


@pytest.fixture
def log_path(tmp_path):
    return tmp_path / "logs" / "audit.jsonl"


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(actions.time, "sleep", lambda s: None)


def lines(path):
    return [json.loads(x) for x in path.read_text().splitlines()]


# --- confirm gate -------------------------------------------------------------

def test_restart_without_confirm_changes_nothing(log_path):
    c = db()
    out = actions.restart_app(FakeClient([c]), "db", path=log_path)
    assert out["status"] == "needs_confirmation"
    assert c.restarts == 0
    assert lines(log_path)[0] | {"ts": None} == {
        "ts": None, "tool": "restart_app", "app": "db", "confirmed": False, "outcome": "proposed"}


def test_clear_cache_without_confirm_changes_nothing(log_path):
    c = web()
    out = actions.clear_cache(FakeClient([c]), "web", path=log_path)
    assert out["status"] == "needs_confirmation" and c.execs == []


# --- restart ------------------------------------------------------------------

def test_confirmed_restart_waits_until_running_and_logs(log_path):
    c = db(ready_after=2)
    out = actions.restart_app(FakeClient([c]), "db", confirm=True, path=log_path)
    assert c.restarts == 1 and c.reloads == 3
    assert out["status"] == "ok" and out["container_status"] == "running"
    entry = lines(log_path)[-1]
    assert entry["confirmed"] is True and entry["outcome"] == "ok" and "seconds" in entry


def test_restart_reports_not_ready_after_timeout(log_path, monkeypatch):
    c = db(ready_after=10**9)  # never comes back
    monkeypatch.setattr(actions, "READY_TIMEOUT_S", 0)
    out = actions.restart_app(FakeClient([c]), "db", confirm=True, path=log_path)
    assert out["status"] == "not_ready"
    assert lines(log_path)[-1]["outcome"] == "not_ready"


def test_unhealthy_container_is_not_ready():
    c = web()
    c.attrs["State"]["Health"] = {"Status": "starting"}
    assert actions._is_ready(c) is False
    c.attrs["State"]["Health"] = {"Status": "healthy"}
    assert actions._is_ready(c) is True


def test_restart_error_is_logged_and_raised(log_path):
    c = db()
    c.restart = lambda timeout=10: (_ for _ in ()).throw(RuntimeError("daemon gone"))
    with pytest.raises(RuntimeError):
        actions.restart_app(FakeClient([c]), "db", confirm=True, path=log_path)
    assert lines(log_path)[-1] | {"ts": None} == {
        "ts": None, "tool": "restart_app", "app": "db", "confirmed": True,
        "outcome": "error", "error": "daemon gone"}


def test_restart_unknown_app(log_path):
    with pytest.raises(docker_ops.AppNotFound):
        actions.restart_app(FakeClient([db()]), "redis", confirm=True, path=log_path)


# --- clear cache --------------------------------------------------------------

def test_confirmed_clear_cache_runs_graceful_reload(log_path):
    c = web()
    out = actions.clear_cache(FakeClient([c]), "web", confirm=True, path=log_path)
    assert c.execs == [["apache2ctl", "graceful"]]
    assert out["status"] == "ok"
    assert lines(log_path)[-1]["outcome"] == "ok"


def test_clear_cache_failure_is_reported(log_path):
    c = web(exec_code=1)
    out = actions.clear_cache(FakeClient([c]), "web", confirm=True, path=log_path)
    assert out["status"] == "error"
    assert lines(log_path)[-1]["error"] == "done"


def test_clear_cache_refused_on_database(log_path):
    with pytest.raises(actions.ActionRefused, match="only works on web apps"):
        actions.clear_cache(FakeClient([db()]), "db", confirm=True, path=log_path)
    assert lines(log_path)[-1]["outcome"] == "refused"


# --- audit log ----------------------------------------------------------------

def test_read_audit_returns_newest_last_and_limits(log_path):
    for i in range(5):
        actions.audit({"tool": "t", "n": i}, log_path)
    assert [e["n"] for e in actions.read_audit(2, log_path)] == [3, 4]


def test_read_audit_empty_when_no_file(log_path):
    assert actions.read_audit(path=log_path) == []
