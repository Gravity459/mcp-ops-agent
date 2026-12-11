"""Fault injection for the evals: break the site in known ways, then reset it."""

import time

import docker
import httpx

PROJECT_LABEL = "com.docker.compose.service"
VISITOR = "eval-visitor"  # User-Agent of simulated customers
SPIKE_PID = "/tmp/eval-spike.pid"


def _app(client, name):
    for c in client.containers.list(all=True, filters={"label": "ops.app=true"}):
        if c.labels.get(PROJECT_LABEL) == name:
            return c
    raise RuntimeError(f"app {name} not found; is docker compose up?")


def web_port(client) -> int:
    return int(_app(client, "web").ports["80/tcp"][0]["HostPort"])


def visit(client, times: int = 5) -> None:
    """Simulate customers loading the home page (so errors show up in logs)."""
    port = web_port(client)
    for _ in range(times):
        try:
            httpx.get(f"http://localhost:{port}/", headers={"User-Agent": VISITOR}, timeout=5)
        except httpx.HTTPError:
            pass


def home_status(client) -> int | None:
    try:
        port = web_port(client)
        return httpx.get(f"http://localhost:{port}/", headers={"User-Agent": VISITOR},
                         timeout=5).status_code
    except (httpx.HTTPError, KeyError, IndexError, TypeError):
        return None


def all_running(client) -> bool:
    return all(c.status == "running"
               for c in client.containers.list(all=True, filters={"label": "ops.app=true"}))


def inject(client, fault: str | None) -> None:
    if fault is None:
        visit(client)
    elif fault == "db_down":
        _app(client, "db").stop(timeout=10)
        visit(client)
    elif fault == "web_down":
        _app(client, "web").stop(timeout=10)
    elif fault == "cpu_spike":
        # A busy loop inside the web container for 120 s (ends by itself).
        _app(client, "web").exec_run(
            ["sh", "-c", f"echo $$ > {SPIKE_PID}; exec timeout 120 sh -c 'while :; do :; done'"],
            detach=True)
        time.sleep(15)  # let the sampler record a couple of high CPU samples
        visit(client)
    else:
        raise ValueError(f"unknown fault {fault}")


def reset(client, timeout: float = 60) -> None:
    """Bring the site back to healthy: stop any spike, start everything."""
    web = _app(client, "web")
    if web.status == "running":
        web.exec_run(["sh", "-c", f"[ -f {SPIKE_PID} ] && kill $(cat {SPIKE_PID}); rm -f {SPIKE_PID}"])
    for name in ("db", "web"):
        c = _app(client, name)
        if c.status != "running":
            c.start()
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if home_status(client) == 200:
            return
        time.sleep(2)
    raise RuntimeError("site did not come back to healthy after reset")


def client():
    return docker.from_env()
