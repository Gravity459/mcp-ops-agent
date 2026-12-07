# MCP Ops Agent

An AI ops assistant for a small hosted PHP site, built on the Model Context Protocol (MCP).
Think of it as a mini Cloudways: an MCP server watches a Dockerized PHP + MySQL app,
and an AI agent uses its tools to find out why the site is slow or broken.

Work in progress (week of 7 Dec 2026).

## Run the customer site

```
cp .env.example .env
docker compose up -d --build
```

Open http://localhost:8080. You should see the database time.

## Connect Claude Desktop

Add this to `%APPDATA%\Claude\claude_desktop_config.json`, then fully restart Claude Desktop:

```json
{
  "mcpServers": {
    "mcp-ops-agent": {
      "command": "uv",
      "args": ["--directory", "C:\\path\\to\\mcp-ops-agent", "run", "server/server.py"]
    }
  }
}
```

Ask Claude: "ping my mcp-ops-agent server".
