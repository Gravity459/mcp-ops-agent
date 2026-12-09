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

Open http://localhost:5000. You should see the database time.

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

## Tools

| Tool | What it returns |
|---|---|
| `ping` | `pong` (server is alive) |
| `list_apps` | Managed containers (label `ops.app=true`): name, status, health, image, http_port |
| `get_metrics(app)` | CPU %, memory MB, and for web apps response time (ms), home page status right now, and 5xx error rate (last 60 s) |
| `get_logs(app, lines=50)` | Last 1 to 500 log lines |
| `detect_anomalies(app=None)` | Rolling z-score of each metric against the last ~5 minutes; flags \|z\| >= 3 and metrics that stopped reporting |

| `restart_app(app, confirm=false)` | Restarts a container and waits until it is running/healthy. Does nothing without `confirm=true` |
| `clear_cache(app, confirm=false)` | Clears PHP OPcache with a graceful Apache reload (web apps only). Does nothing without `confirm=true` |
| `get_audit_log(limit=20)` | Recent proposals and actions from `logs/audit.jsonl` |

Action tools are safe by default: the first call only describes what would happen,
and every proposal and action is written to the audit log.

A background sampler records every app's metrics every 10 s (last 30 samples, in memory).
Anomaly checks start after about 10 samples (~100 s).

Try: "Is my shop site healthy? Check the metrics and logs." or "Is anything unusual right now?"

## Run the agent

A LangGraph agent connects to the MCP server as a client, investigates,
explains the root cause, and asks you before any action runs.

```
# needs GEMINI_API_KEY in .env (free tier works)
uv run agent/ops_agent.py "My shop site is broken. Find out why and fix it."
uv run agent/ops_agent.py          # chat mode
```

Two safety locks: the agent pauses for your y/n before `restart_app` or
`clear_cache` (LangGraph human-in-the-loop), and the server itself refuses
to act without `confirm=true`.

## Tests

```
uv run pytest
```
