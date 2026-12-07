"""MCP Ops Agent server.

Exposes ops tools for a small hosted PHP site.
Runs over stdio: Claude Desktop starts it as a child process.
Never print() here: stdout carries the MCP protocol. Use logging (stderr).
"""

import logging

from mcp.server import MCPServer

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mcp-ops-agent")

mcp = MCPServer(
    "mcp-ops-agent",
    instructions="Ops tools for a hosted PHP + MySQL site running in Docker.",
)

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

if __name__ == "__main__":
    mcp.run()  # stdio transport by default
