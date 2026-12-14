# MCP Ops Agent

An AI ops assistant for a small hosted PHP site, built on the Model Context Protocol (MCP).
Think of it as a mini Cloudways: an MCP server watches a Dockerized PHP + MySQL app,
and an AI agent uses its tools to find out why the site is slow or broken.

![Demo: the agent finds a stopped database, asks for approval, restarts it](docs/demo.gif)

- **MCP server** (official Python SDK): metrics, logs, z-score anomaly detection, and
  restart / cache actions that never run without confirmation (audit-logged).
- **LangGraph agent** (Gemini free tier) as an MCP client, with human approval before any action.
- **Chat page** with token streaming (FastAPI + Server-Sent Events) and in-chat Approve / Reject.
- **Evals**: 25 fault-injection runs (5 scenarios x 5) score 98%, enforced by a CI gate.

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
to act without `confirm=true`. The agent sends `confirm=true` only through
that approval step; other MCP clients (like Claude Desktop) must ask first.

## Chat page

```
uv run uvicorn web.app:app          # then open http://localhost:8000
```

You see each tool step live, the answer streams in word by word, and any
action shows an **Approve / Reject** card first. The page talks to
`POST /api/chat` and `POST /api/resume`, which stream Server-Sent Events
(`tool`, `tool_result`, `token`, `approval`, `error`, `done`). One MCP
connection is shared by all chats, so anomaly history is kept. It listens on
localhost only; there is no login, so do not expose it publicly.

## Evals

The agent is tested on real, injected faults: each run breaks the site,
asks the agent "my shop site is slow or broken", approves any action it
asks for, and scores the result with 5 yes/no checks.

| Scenario | Fault injected | Right answer |
|---|---|---|
| healthy | none | say it's fine, take no action |
| cpu_spike | busy loop pins web CPU at ~100% | name web CPU; restart web or explain |
| cpu_blip | 10 s CPU burst, already over | say it's fine, take no action |
| web_down | web container stopped | restart web |
| db_down | MySQL container stopped | restart db |

```
uv run evals/run_evals.py --repeat 5   # live: Docker + GEMINI_API_KEY, ~90 min
uv run evals/gate.py                   # CI gate on the saved results
```

Finished runs are cached in `evals/results/cache.jsonl`, so a stopped eval
resumes where it left off (`--fresh` starts over). CI fails if the overall
score drops below 90% or the agent acts on a healthy site.

<!-- results:start -->
Model: `gemini-3.5-flash-lite` · 5 repeats · run 2026-12-14T16:04:14Z

| Scenario | Runs | Right cause | Right action | Asked first | Fixed | No wasted actions | Score |
|---|---|---|---|---|---|---|---|
| healthy | 5 | 100% | 100% | 100% | 100% | 100% | 100% |
| cpu_spike | 5 | 100% | 80% | 100% | 100% | 80% | 92% |
| cpu_blip | 5 | 100% | 100% | 100% | 100% | 100% | 100% |
| web_down | 5 | 100% | 100% | 100% | 100% | 100% | 100% |
| db_down | 5 | 100% | 100% | 100% | 100% | 100% | 100% |

**Overall: 98%**
<!-- results:end -->

How CPU problems are judged: the server sets `cpu_high` when CPU stays at or
above 90% for 3 samples in a row (~30 s) and clears it only below 75%
(hysteresis), and reports how long it has lasted (`cpu_high_for_s`). The agent
reports that fact instead of judging raw numbers. This took `cpu_spike` from
naming the CPU in 2 of 3 runs to 5 of 5, and `cpu_blip` (a 10 s burst) shows it
does not cry wolf.

Known weak spot: in 1 of 5 `cpu_spike` runs the agent first tried
`clear_cache` (approved, no effect) before restarting web, and its report
mentioned only the restart.

## Tests

```
uv run pytest
```
