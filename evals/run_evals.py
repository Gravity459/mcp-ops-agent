"""Run the fault-injection evals against the real agent and MCP server.

    uv run evals/run_evals.py --repeat 3

Needs Docker (docker compose up -d) and GEMINI_API_KEY in .env.
Writes evals/results/latest.json and evals/results/latest.md.
Each finished run is cached in evals/results/cache.jsonl, so a stopped eval
resumes where it left off. Use --fresh to start over.
Every action the agent asks for is approved, so we can see what it would do;
the scores then check whether those actions were the right ones.
"""

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "server"), str(ROOT / "evals")]

from dotenv import load_dotenv  # noqa: E402
from fastmcp import Client  # noqa: E402

import faults  # noqa: E402
import ops_agent  # noqa: E402
from actions import AUDIT_PATH  # noqa: E402
from report import write_markdown  # noqa: E402
from scenarios import SCENARIOS  # noqa: E402
from score import score_run, summarize  # noqa: E402

RESULTS = ROOT / "evals" / "results"
WARMUP_S = int(os.getenv("EVAL_WARMUP_S", "120"))   # sampler needs ~10 samples before detect_anomalies judges
COOLDOWN_S = int(os.getenv("EVAL_COOLDOWN_S", "90"))  # let the 60 s error window and the baseline settle
CACHE = RESULTS / "cache.jsonl"


def fingerprint(model_name: str, tools: list) -> str:
    """Changes whenever the model, prompt or tool descriptions change.

    Cached runs from an older prompt are then ignored, so one results table
    never mixes runs from different agent versions.
    """
    parts = [model_name, ops_agent.SYSTEM_PROMPT] + sorted(
        f"{t.name}|{t.description}|{json.dumps(t.args, sort_keys=True)}" for t in tools)
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:12]


def load_cache(fp: str | None = None) -> dict:
    """Finished runs keyed by (repeat, scenario); only runs with fingerprint fp."""
    if not CACHE.exists():
        return {}
    runs = [json.loads(x) for x in CACHE.read_text().splitlines() if x.strip()]
    return {(r["repeat"], r["scenario"]): r for r in runs
            if fp is None or r.get("fingerprint") == fp}


def save_to_cache(run: dict) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    with CACHE.open("a") as f:
        f.write(json.dumps(run, default=list) + "\n")


def audit_entries() -> list[dict]:
    if not AUDIT_PATH.exists():
        return []
    return [json.loads(x) for x in AUDIT_PATH.read_text().splitlines() if x.strip()]


def executed_actions(before: int) -> list[tuple]:
    """Confirmed actions written to the audit log after the first `before` entries."""
    return [(e["tool"], e["app"]) for e in audit_entries()[before:]
            if e.get("confirmed") and e.get("outcome") not in ("proposed", "refused")]


def audit_len() -> int:
    return len(audit_entries())


async def run_one(agent, docker, scenario) -> dict:
    faults.reset(docker)
    faults.inject(docker, scenario.fault)
    approvals = []

    def approve(req):  # record what the human was asked, then say yes
        approvals.append((req["name"], req["args"].get("app")))
        return {"type": "approve"}

    before = audit_len()
    start = time.monotonic()
    error = None
    try:
        report = await ops_agent.ask_agent(agent, scenario.question, str(uuid.uuid4()),
                                           approve=approve)
    except Exception as e:  # a crash is a failed run, not a crashed eval
        report, error = "", f"{type(e).__name__}: {e}"
    seconds = round(time.monotonic() - start, 1)
    time.sleep(3)
    executed = executed_actions(before)
    checks = score_run(scenario, report, approvals, executed,
                       faults.home_status(docker), faults.all_running(docker))
    return {"scenario": scenario.name, "checks": checks, "approvals": approvals,
            "executed": executed, "seconds": seconds, "report": report, "error": error}


async def main(repeat: int, only: list[str], fresh: bool) -> None:
    load_dotenv(ROOT / ".env")
    if fresh:
        CACHE.unlink(missing_ok=True)
    scenarios = [s for s in SCENARIOS if not only or s.name in only]
    model_name = ops_agent.os.getenv("OPS_AGENT_MODEL", ops_agent.DEFAULT_MODEL)
    async with ops_agent.MCPAdapter(Client(ops_agent.server_transport())) as adapter:
        tools = ops_agent.select_tools(await adapter.list_tools())
        fp = fingerprint(model_name, tools)
        cache = load_cache(fp)
        todo = [(i, s) for i in range(1, repeat + 1) for s in scenarios
                if (i, s.name) not in cache]
        print(f"agent version {fp}: {len(cache)} runs cached, {len(todo)} to go", flush=True)
        if todo:
            docker = faults.client()
            faults.reset(docker)
            agent = ops_agent.build_agent(ops_agent.make_model(), tools)
            print(f"warming up {WARMUP_S} s so anomaly detection has a baseline...", flush=True)
            await asyncio.sleep(WARMUP_S)
            for i, s in todo:
                print(f"\n=== repeat {i}/{repeat}: {s.name} ===", flush=True)
                run = await run_one(agent, docker, s) | {"repeat": i, "fingerprint": fp}
                print(f"score {run['checks']['score']}  executed {run['executed']}", flush=True)
                if run["error"]:  # e.g. Gemini quota: stop now, don't burn calls or cache a bad run
                    print(f"STOPPING: agent error: {run['error']}", flush=True)
                    faults.reset(docker)
                    sys.exit(1)
                save_to_cache(run)
                cache[(i, s.name)] = run
                faults.reset(docker)
                await asyncio.sleep(COOLDOWN_S)

    runs = [cache[(i, s.name)] for i in range(1, repeat + 1) for s in scenarios]

    result = {
        "ran_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": model_name,
        "agent_version": fp,
        "repeat": repeat,
        "summary": summarize(runs),
        "runs": runs,
    }
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "latest.json").write_text(json.dumps(result, indent=2, default=list) + "\n")
    write_markdown(result, RESULTS / "latest.md")
    print("\n" + (RESULTS / "latest.md").read_text())


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--repeat", type=int, default=3)
    p.add_argument("--only", nargs="*", default=[], help="scenario names to run")
    p.add_argument("--fresh", action="store_true", help="ignore cached runs and start over")
    a = p.parse_args()
    asyncio.run(main(a.repeat, a.only, a.fresh))
