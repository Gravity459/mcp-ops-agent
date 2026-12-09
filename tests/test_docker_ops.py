"""Unit tests for docker_ops with a fake Docker client (no Docker needed)."""

from datetime import datetime, timezone

import pytest

import docker_ops


class FakeContainer:
    def __init__(self, name, service, status="running", ports=None, health=None,
                 image="img", logs=b"", stats=None):
        self.name = name
        self.labels = {docker_ops.SERVICE_LABEL: service} if service else {}
        self.status = status
        self.ports = ports or {}
        state = {"Health": {"Status": health}} if health else {}
        self.attrs = {"State": state, "Config": {"Image": image}}
        self._logs = logs
        self._stats = stats
        self.log_calls = []

    def logs(self, tail, timestamps=False, since=None):
        self.log_calls.append(tail)
        self.since = since
        return self._logs

    def stats(self, stream=False):
        return self._stats


class FakeContainers:
    def __init__(self, items):
        self.items = items
        self.last_filters = None

    def list(self, all=False, filters=None):
        self.last_filters = filters
        return self.items


class FakeClient:
    def __init__(self, items):
        self.containers = FakeContainers(items)


STATS = {
    "cpu_stats": {"cpu_usage": {"total_usage": 300}, "system_cpu_usage": 2000, "online_cpus": 2},
    "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 1000},
    "memory_stats": {"usage": 50 * 1024 * 1024, "stats": {"inactive_file": 10 * 1024 * 1024}},
}

ACCESS_LOGS = (
    b'1.2.3.4 - - [07/Dec/2026:10:19:22 +0000] "GET / HTTP/1.1" 200 175 "-" "curl"\n'
    b'[php:notice] DB connection failed: SQLSTATE[HY000] [2002]\n'
    b'1.2.3.4 - - [07/Dec/2026:10:19:27 +0000] "GET / HTTP/1.1" 500 226 "-" "curl"\n'
    b'1.2.3.4 - - [07/Dec/2026:10:19:28 +0000] "POST /cart HTTP/1.1" 503 10 "-" "curl"\n'
    b'1.2.3.4 - - [07/Dec/2026:10:19:29 +0000] "GET /health.php HTTP/1.1" 200 2 "-" "curl"\n'
)


def web(**kw):
    return FakeContainer("proj-web-1", "web",
                         ports={"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "5001"}]}, **kw)


def db(**kw):
    return FakeContainer("proj-db-1", "db", health="healthy", image="mysql:8.4", **kw)


# --- list_apps / find_app -------------------------------------------------

def test_list_apps_only_asks_for_labelled_containers():
    client = FakeClient([web(), db()])
    apps = docker_ops.list_apps(client)
    assert client.containers.last_filters == {"label": "ops.app=true"}
    assert [a["name"] for a in apps] == ["db", "web"]
    assert apps[0] == {"name": "db", "container": "proj-db-1", "status": "running",
                       "health": "healthy", "image": "mysql:8.4", "http_port": None}
    assert apps[1]["http_port"] == 5001


def test_find_app_by_service_or_container_name():
    client = FakeClient([web(), db()])
    assert docker_ops.find_app(client, "web").name == "proj-web-1"
    assert docker_ops.find_app(client, "proj-db-1").name == "proj-db-1"


def test_unknown_app_lists_known_names():
    with pytest.raises(docker_ops.AppNotFound, match="Known apps: db, web"):
        docker_ops.find_app(FakeClient([web(), db()]), "redis")


# --- metric maths ---------------------------------------------------------

def test_cpu_percent_matches_docker_stats_formula():
    # (200 / 1000) * 2 cpus * 100 = 40%
    assert docker_ops.cpu_percent(STATS) == 40.0


def test_cpu_percent_is_zero_without_a_previous_sample():
    stats = {"cpu_stats": STATS["cpu_stats"],
             "precpu_stats": {"cpu_usage": {"total_usage": 300}, "system_cpu_usage": 2000}}
    assert docker_ops.cpu_percent(stats) == 0.0


def test_memory_excludes_page_cache():
    assert docker_ops.memory_mb(STATS) == 40.0


def test_error_rate_counts_only_access_lines():
    lines = ACCESS_LOGS.decode().splitlines()
    # 2 of 3 real requests were 5xx; the /health.php probe is ignored
    assert docker_ops.error_rate(lines) == (0.667, 3)


def test_error_rate_skips_our_own_probes():
    probe = ('1.2.3.4 - - [07/Dec/2026:10:19:30 +0000] "GET / HTTP/1.1" 500 226 "-" '
             '"mcp-ops-agent-probe"')
    assert docker_ops.error_rate([probe]) == (None, 0)


def test_home_status_none_when_site_is_down():
    assert docker_ops.home_status(1, timeout=0.5) is None


def test_error_rate_none_without_requests():
    assert docker_ops.error_rate(["mysqld: ready for connections"]) == (None, 0)


# --- get_metrics ----------------------------------------------------------

def test_get_metrics_web(monkeypatch):
    monkeypatch.setattr(docker_ops, "response_ms", lambda port: 12.5)
    monkeypatch.setattr(docker_ops, "home_status", lambda port: 500)
    m = docker_ops.get_metrics(FakeClient([web(logs=ACCESS_LOGS, stats=STATS)]), "web")
    assert m == {"app": "web", "status": "running", "cpu_percent": 40.0, "memory_mb": 40.0,
                 "response_ms": 12.5, "home_status": 500, "error_rate": 0.667,
                 "requests_sampled": 3}


def test_error_rate_only_reads_the_last_minute(monkeypatch):
    monkeypatch.setattr(docker_ops, "response_ms", lambda port: 1.0)
    monkeypatch.setattr(docker_ops, "home_status", lambda port: 200)
    c = web(logs=ACCESS_LOGS, stats=STATS)
    docker_ops.get_metrics(FakeClient([c]), "web")
    age = (datetime.now(timezone.utc) - c.since).total_seconds()
    assert 59 <= age <= 61


def test_web_without_requests_has_zero_error_rate(monkeypatch):
    monkeypatch.setattr(docker_ops, "response_ms", lambda port: 1.0)
    monkeypatch.setattr(docker_ops, "home_status", lambda port: 200)
    m = docker_ops.get_metrics(FakeClient([web(logs=b"", stats=STATS)]), "web")
    assert m["error_rate"] == 0.0 and m["requests_sampled"] == 0


def test_get_metrics_db_has_no_http_metrics():
    m = docker_ops.get_metrics(FakeClient([db(stats=STATS)]), "db")
    assert m["cpu_percent"] == 40.0
    assert m["response_ms"] is None and m["error_rate"] is None


def test_get_metrics_stopped_app_returns_nones():
    m = docker_ops.get_metrics(FakeClient([db(status="exited")]), "db")
    assert m["status"] == "exited" and m["cpu_percent"] is None


def test_response_ms_none_when_site_is_down():
    assert docker_ops.response_ms(1, timeout=0.5) is None  # nothing listens on port 1


# --- get_logs -------------------------------------------------------------

def test_get_logs_returns_lines():
    out = docker_ops.get_logs(FakeClient([web(logs=ACCESS_LOGS)]), "web", lines=10)
    assert out["app"] == "web"
    assert "DB connection failed" in out["lines"][1]


@pytest.mark.parametrize("asked,used", [(0, 1), (-5, 1), (50, 50), (10_000, 500)])
def test_get_logs_clamps_line_count(asked, used):
    c = web(logs=b"")
    docker_ops.get_logs(FakeClient([c]), "web", lines=asked)
    assert c.log_calls == [used]
