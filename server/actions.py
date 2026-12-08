"""Action tools with a safety catch: nothing runs without confirm=True.

Every proposal and every action is appended to an audit log
(one JSON object per line), so there is always a record of what
the AI suggested, what was approved, and what happened.
"""

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import docker_ops

AUDIT_PATH = Path(__file__).resolve().parent.parent / "logs" / "audit.jsonl"
READY_TIMEOUT_S = 30
MAX_AUDIT_ENTRIES = 200


class ActionRefused(ValueError):
    """The action is not allowed for this app (e.g. clear_cache on MySQL)."""


# --- audit log ----------------------------------------------------------------

def audit(entry: dict, path: Path = AUDIT_PATH) -> dict:
    """Append one event to the audit log and return it."""
    entry = {"ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")} | entry
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def read_audit(limit: int = 20, path: Path = AUDIT_PATH) -> list[dict]:
    """Most recent audit events, newest last."""
    if not path.exists():
        return []
    limit = max(1, min(limit, MAX_AUDIT_ENTRIES))
    lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    return [json.loads(line) for line in lines if line.strip()]


def _needs_confirmation(tool: str, app: str, what: str, path: Path) -> dict:
    audit({"tool": tool, "app": app, "confirmed": False, "outcome": "proposed"}, path)
    return {
        "status": "needs_confirmation",
        "tool": tool,
        "app": app,
        "will_do": what,
        "message": "Nothing was changed. Ask the user to approve, then call "
                   "again with confirm=true.",
    }


# --- readiness ----------------------------------------------------------------

def _is_ready(container) -> bool:
    """Running, and healthy too if the container has a healthcheck."""
    if container.status != "running":
        return False
    health = container.attrs["State"].get("Health", {}).get("Status")
    return health in (None, "healthy")


def wait_until_ready(container, timeout: float | None = None, poll: float = 1.0) -> bool:
    timeout = READY_TIMEOUT_S if timeout is None else timeout
    deadline = time.monotonic() + timeout
    while True:
        container.reload()  # refresh status and health from Docker
        if _is_ready(container):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)


# --- actions --------------------------------------------------------------------

def restart_app(client, app: str, confirm: bool = False, path: Path = AUDIT_PATH) -> dict:
    c = docker_ops.find_app(client, app)  # unknown app -> AppNotFound
    name = docker_ops._app_name(c)
    if not confirm:
        return _needs_confirmation("restart_app", name,
                                   f"Restart container {c.name} (status now: {c.status}).", path)

    start = time.monotonic()
    try:
        # restart() also starts a stopped container.
        c.restart(timeout=10)
        ready = wait_until_ready(c)
    except Exception as e:
        audit({"tool": "restart_app", "app": name, "confirmed": True,
               "outcome": "error", "error": str(e)}, path)
        raise
    seconds = round(time.monotonic() - start, 1)
    outcome = "ok" if ready else "not_ready"
    audit({"tool": "restart_app", "app": name, "confirmed": True,
           "outcome": outcome, "seconds": seconds}, path)
    return {"status": outcome, "app": name, "container_status": c.status,
            "health": c.attrs["State"].get("Health", {}).get("Status"),
            "seconds": seconds}


def clear_cache(client, app: str, confirm: bool = False, path: Path = AUDIT_PATH) -> dict:
    c = docker_ops.find_app(client, app)
    name = docker_ops._app_name(c)
    if docker_ops.host_port(c) is None:
        audit({"tool": "clear_cache", "app": name, "confirmed": confirm,
               "outcome": "refused", "error": "not a web app"}, path)
        raise ActionRefused(f"clear_cache only works on web apps; '{name}' has no web port.")
    if not confirm:
        return _needs_confirmation(
            "clear_cache", name,
            "Clear PHP OPcache with a graceful Apache reload (no downtime).", path)

    # A graceful reload replaces Apache's PHP workers, which empties OPcache,
    # while requests already in flight are allowed to finish.
    result = c.exec_run(["apache2ctl", "graceful"])
    ok = result.exit_code == 0
    output = result.output.decode("utf-8", errors="replace").strip()
    audit({"tool": "clear_cache", "app": name, "confirmed": True,
           "outcome": "ok" if ok else "error", **({} if ok else {"error": output})}, path)
    return {"status": "ok" if ok else "error", "app": name,
            "cleared": "PHP OPcache (graceful Apache reload)", "output": output}
