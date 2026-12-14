"""MCP Ops Agent server.

Exposes ops tools for a small hosted PHP site (mini Cloudways).
Runs over stdio: Claude Desktop starts it as a child process.
Never print() here: stdout carries the MCP protocol. Use logging (stderr).
"""

import logging
from contextlib import asynccontextmanager
from functools import cache

import docker
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

import actions
import anomaly
import cpu_guard
import docker_ops
from sampler import INTERVAL_S, Sampler

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mcp-ops-agent")


def _collect_all() -> dict[str, dict]:
    """One metrics sample for every managed app (used by the sampler)."""
    client = docker_client()
    return {a["name"]: docker_ops.get_metrics(client, a["name"])
            for a in docker_ops.list_apps(client)}


sampler = Sampler(_collect_all)


@asynccontextmanager
async def lifespan(server):
    """Run the background sampler for as long as the MCP server runs."""
    sampler.start()
    log.info("sampler started")
    try:
        yield {}
    finally:
        sampler.stop()


mcp = MCPServer(
    "mcp-ops-agent",
    instructions="Ops tools for a hosted PHP + MySQL site running in Docker.",
    lifespan=lifespan,
)


@cache
def docker_client():
    """One Docker client per server process (created on first use)."""
    try:
        return docker.from_env()
    except docker.errors.DockerException as e:
        raise ToolError(f"Cannot reach Docker. Is Docker Desktop running? ({e})")


def _run(fn, *args):
    """Turn expected failures into clear tool errors the model can read."""
    try:
        return fn(docker_client(), *args)
    except (docker_ops.AppNotFound, actions.ActionRefused) as e:
        raise ToolError(str(e))
    except docker.errors.DockerException as e:
        raise ToolError(f"Docker error: {e}")


@mcp.tool()
def ping() -> str:
    """Check that the MCP Ops Agent server is alive. Returns 'pong'."""
    log.info("ping called")
    return "pong"

@mcp.tool()
def wake_up() -> str:
    """Wake up the MCP server. Returns 'I am awake boss!'."""
    log.info("wake_up called")
    return "I am awake boss!"

@mcp.tool()
def list_apps() -> list[dict]:
    """List the hosted apps (Docker containers) this server manages.

    Returns name, container, status, health, image and http_port for each.
    Call this first to learn valid app names for the other tools.
    """
    log.info("list_apps called")
    return _run(docker_ops.list_apps)


@mcp.tool()
def get_metrics(app: str) -> dict:
    """Get live health metrics for one app (e.g. 'web' or 'db').

    Returns cpu_percent, memory_mb and, for web apps, response_ms
    (time to load /health.php), home_status (HTTP status of the home page
    right now, e.g. 200 or 500; best check that a fix worked) and error_rate
    (share of 5xx responses from real visitors in the last 60 seconds; it
    lags, so old errors still count for up to a minute after a fix).
    cpu_high is true when CPU has stayed >= 90% for 3 samples in a row
    (~30 s) and has not yet dropped below 75%; cpu_high_for_s says for how
    long. A high CPU is a problem even if the home page still loads.
    None means not available.
    """
    log.info("get_metrics called for %s", app)
    current = _run(docker_ops.get_metrics, app)
    return current | cpu_flag(app, current)


def cpu_flag(app: str, current: dict) -> dict:
    """Sustained-high-CPU flag over the sampler history plus the fresh sample."""
    values = [h.get("cpu_percent") for h in sampler.history(app)] + [current.get("cpu_percent")]
    return cpu_guard.cpu_state(values, INTERVAL_S)


@mcp.tool()
def get_logs(app: str, lines: int = 50) -> dict:
    """Get the most recent log lines for one app (1 to 500 lines, default 50).

    Web logs include Apache access lines and PHP errors such as
    'DB connection failed'.
    """
    log.info("get_logs called for %s (%d lines)", app, lines)
    return _run(docker_ops.get_logs, app, lines)


@mcp.tool()
def detect_anomalies(app: str | None = None) -> list[dict]:
    """Check apps for unusual metrics compared with their own recent history.

    Takes a fresh sample and compares it with the last ~5 minutes
    (rolling z-score, |z| >= 3 = anomaly) for cpu_percent, memory_mb,
    response_ms and error_rate. direction is 'up', 'down' or 'missing'
    (no reading any more, e.g. the app stopped). Needs about 10 samples
    (~100 s after start) before it judges; until then status is 'warming_up'.
    Also reports cpu_high / cpu_high_for_s (see get_metrics). verdict is
    'problem' when any anomaly fired or cpu_high is true, else 'ok'.
    Pass an app name, or leave empty to check every app.
    """
    log.info("detect_anomalies called for %s", app or "all apps")
    names = [app] if app else [a["name"] for a in _run(docker_ops.list_apps)]
    results = []
    for name in names:
        current = _run(docker_ops.get_metrics, name)
        result = anomaly.detect(current, sampler.history(name)) | cpu_flag(name, current)
        result["verdict"] = "problem" if result["anomalies"] or result["cpu_high"] else "ok"
        results.append(result)
    return results


@mcp.tool()
def restart_app(app: str, confirm: bool = False) -> dict:
    """Restart one app's container (also starts it if it is stopped).

    SAFETY: without confirm=true nothing happens; you get back what would be
    done. Always ask the user first, and only call with confirm=true after
    they say yes. Waits up to 30 s for the app to be running (and healthy).
    Every call is written to the audit log.
    """
    log.info("restart_app called for %s (confirm=%s)", app, confirm)
    return _run(actions.restart_app, app, confirm)


@mcp.tool()
def clear_cache(app: str, confirm: bool = False) -> dict:
    """Clear the PHP OPcache of a web app (graceful Apache reload, no downtime).

    SAFETY: without confirm=true nothing happens. Ask the user first.
    Only works on web apps (not on the database). Logged to the audit log.
    """
    log.info("clear_cache called for %s (confirm=%s)", app, confirm)
    return _run(actions.clear_cache, app, confirm)


@mcp.tool()
def get_audit_log(limit: int = 20) -> list[dict]:
    """Recent actions and proposals from the audit log (newest last, max 200).

    Shows what was proposed, what the user confirmed, and the outcome.
    """
    log.info("get_audit_log called (limit=%d)", limit)
    return actions.read_audit(limit)


if __name__ == "__main__":
    mcp.run()  # stdio transport by default
