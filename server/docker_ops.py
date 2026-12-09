"""Read-only Docker helpers behind the MCP tools.

Kept separate from server.py so the logic can be unit tested
with a fake Docker client (no Docker needed in tests).
"""

import re
import time
from datetime import datetime, timedelta, timezone

import httpx

APP_LABEL = "ops.app=true"
SERVICE_LABEL = "com.docker.compose.service"
HEALTH_PATH = "/health.php"
HOME_PATH = "/"
PROBE_AGENT = "mcp-ops-agent-probe"  # User-Agent of our own checks
ERROR_WINDOW_S = 60  # error rate looks at requests from the last minute
LOG_SCAN_LINES = 2000  # safety cap on lines read for the error rate
MAX_LOG_LINES = 500

# Apache access log line: ... "GET / HTTP/1.1" 500 226 ...
ACCESS_LINE = re.compile(r'"[A-Z]+ \S+ HTTP/[\d.]+" (\d{3}) ')


class AppNotFound(ValueError):
    """Raised when a tool is called with an app name we do not manage."""


def _app_name(container) -> str:
    """Friendly name: the compose service (web, db), else the container name."""
    return container.labels.get(SERVICE_LABEL) or container.name


def _managed(client) -> list:
    """Only containers labelled ops.app=true. Everything else stays invisible."""
    return client.containers.list(all=True, filters={"label": APP_LABEL})


def find_app(client, app: str):
    """Return the managed container for `app`, or raise AppNotFound."""
    containers = _managed(client)
    for c in containers:
        if app in (_app_name(c), c.name):
            return c
    known = sorted(_app_name(c) for c in containers)
    raise AppNotFound(f"Unknown app '{app}'. Known apps: {', '.join(known) or 'none'}")


def host_port(container) -> int | None:
    """Host port published for container port 80, if any."""
    bindings = (container.ports or {}).get("80/tcp") or []
    return int(bindings[0]["HostPort"]) if bindings else None


def list_apps(client) -> list[dict]:
    apps = []
    for c in _managed(client):
        apps.append(
            {
                "name": _app_name(c),
                "container": c.name,
                "status": c.status,  # running, exited, restarting ...
                "health": c.attrs["State"].get("Health", {}).get("Status"),
                # Config.Image avoids an extra image lookup that can 404.
                "image": c.attrs["Config"]["Image"],
                "http_port": host_port(c),
            }
        )
    return sorted(apps, key=lambda a: a["name"])


def cpu_percent(stats: dict) -> float:
    """Same formula as `docker stats`: share of total CPU since last sample."""
    cpu, pre = stats["cpu_stats"], stats["precpu_stats"]
    cpu_delta = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
    sys_delta = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
    cpus = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [1])
    if cpu_delta <= 0 or sys_delta <= 0:
        return 0.0
    return round(cpu_delta / sys_delta * cpus * 100, 2)


def memory_mb(stats: dict) -> float:
    """Used memory minus page cache (cgroup v1 or v2), in MB."""
    mem = stats.get("memory_stats", {})
    inner = mem.get("stats", {})
    cache = inner.get("total_inactive_file", inner.get("inactive_file", 0))
    return round((mem.get("usage", 0) - cache) / 1024 / 1024, 1)


def error_rate(log_lines: list[str]) -> tuple[float | None, int]:
    """Share of HTTP responses that were 5xx. None when there were no requests.

    Our own probes (health page, home page check) are skipped, so only
    real visitors count.
    """
    codes = [
        int(m.group(1))
        for line in log_lines
        if PROBE_AGENT not in line and HEALTH_PATH not in line
        and (m := ACCESS_LINE.search(line))
    ]
    if not codes:
        return None, 0
    errors = sum(1 for code in codes if code >= 500)
    return round(errors / len(codes), 3), len(codes)


def _probe(port: int, path: str, timeout: float):
    return httpx.get(f"http://localhost:{port}{path}", timeout=timeout,
                     headers={"User-Agent": PROBE_AGENT})


def response_ms(port: int, timeout: float = 5.0) -> float | None:
    """Time a GET to the health page. None when the site does not answer."""
    start = time.perf_counter()
    try:
        _probe(port, HEALTH_PATH, timeout)
    except httpx.HTTPError:
        return None
    return round((time.perf_counter() - start) * 1000, 1)


def home_status(port: int, timeout: float = 5.0) -> int | None:
    """HTTP status of the home page right now (it uses the DB). None = no answer.

    Unlike error_rate (last 60 s), this shows at once whether a fix worked.
    """
    try:
        return _probe(port, HOME_PATH, timeout).status_code
    except httpx.HTTPError:
        return None


def read_logs(container, lines: int, since: datetime | None = None) -> list[str]:
    kwargs = {"tail": lines, "timestamps": False}
    if since is not None:
        kwargs["since"] = since
    raw = container.logs(**kwargs)
    return raw.decode("utf-8", errors="replace").splitlines()


def get_metrics(client, app: str) -> dict:
    c = find_app(client, app)
    result = {"app": _app_name(c), "status": c.status}
    if c.status != "running":
        # A stopped container has no live stats: say so instead of guessing.
        return result | {"cpu_percent": None, "memory_mb": None, "response_ms": None,
                         "home_status": None, "error_rate": None, "requests_sampled": 0}

    stats = c.stats(stream=False)  # waits ~1 s so CPU has two samples
    result |= {"cpu_percent": cpu_percent(stats), "memory_mb": memory_mb(stats)}

    port = host_port(c)
    if port is None:  # not a web app (e.g. MySQL): no HTTP metrics
        return result | {"response_ms": None, "home_status": None,
                         "error_rate": None, "requests_sampled": 0}

    # Time window, not a line count: old errors age out after a minute,
    # and a new outage shows up at once instead of being diluted.
    since = datetime.now(timezone.utc) - timedelta(seconds=ERROR_WINDOW_S)
    rate, sampled = error_rate(read_logs(c, LOG_SCAN_LINES, since=since))
    if rate is None:
        rate = 0.0  # a web app with no requests this minute had no errors
    return result | {"response_ms": response_ms(port), "home_status": home_status(port),
                     "error_rate": rate, "requests_sampled": sampled}


def get_logs(client, app: str, lines: int = 50) -> dict:
    c = find_app(client, app)
    lines = max(1, min(lines, MAX_LOG_LINES))  # keep replies small for the model
    return {"app": _app_name(c), "lines": read_logs(c, lines)}
