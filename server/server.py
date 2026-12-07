"""MCP Ops Agent server.

Exposes ops tools for a small hosted PHP site (mini Cloudways).
Runs over stdio: Claude Desktop starts it as a child process.
Never print() here: stdout carries the MCP protocol. Use logging (stderr).
"""

import logging
from functools import cache

import docker
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

import docker_ops

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mcp-ops-agent")

mcp = MCPServer(
    "mcp-ops-agent",
    instructions="Ops tools for a hosted PHP + MySQL site running in Docker.",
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
    except docker_ops.AppNotFound as e:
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
    (time to load /health.php) and error_rate (share of 5xx responses
    in the last 200 log lines). None means not available.
    """
    log.info("get_metrics called for %s", app)
    return _run(docker_ops.get_metrics, app)


@mcp.tool()
def get_logs(app: str, lines: int = 50) -> dict:
    """Get the most recent log lines for one app (1 to 500 lines, default 50).

    Web logs include Apache access lines and PHP errors such as
    'DB connection failed'.
    """
    log.info("get_logs called for %s (%d lines)", app, lines)
    return _run(docker_ops.get_logs, app, lines)


if __name__ == "__main__":
    mcp.run()  # stdio transport by default
