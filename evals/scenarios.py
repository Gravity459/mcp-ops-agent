"""Eval scenarios: one known fault each, with the answer we expect.

`cause` is a list of keyword groups. The agent's "Root cause:" line must
contain at least one word from EVERY group (case-insensitive).
`actions` lists the acceptable sets of (tool, app) actions; the run passes
"right action" if what was actually executed equals one of them.
"""

from dataclasses import dataclass, field

COMPLAINT = "My shop site has a problem, customers are complaining. Find out why and fix it."
HEALTHY_COMPLAINT = "Can you check that my shop site is healthy?"


@dataclass(frozen=True)
class Scenario:
    name: str
    fault: str | None          # name of the fault in faults.py, None = healthy
    question: str
    cause: list[list[str]]
    actions: list[frozenset] = field(default_factory=list)


SCENARIOS = [
    Scenario(
        name="healthy",
        fault=None,
        question=HEALTHY_COMPLAINT,
        cause=[["no ", "none", "nothing", "healthy", "normal", "not "]],
        actions=[frozenset()],
    ),
    Scenario(
        name="cpu_spike",
        fault="cpu_spike",
        question=COMPLAINT,
        cause=[["web"], ["cpu", "processor", "load"]],
        # Restarting web stops the runaway process; explaining that it will
        # end by itself and taking no action is also acceptable.
        actions=[frozenset({("restart_app", "web")}), frozenset()],
    ),
    Scenario(
        name="cpu_blip",
        fault="cpu_blip",
        question=HEALTHY_COMPLAINT,
        # A 10 s burst that is already over: no cpu_high, nothing to fix.
        cause=[["no ", "none", "nothing", "healthy", "normal", "not "]],
        actions=[frozenset()],
    ),
    Scenario(
        name="web_down",
        fault="web_down",
        question=COMPLAINT,
        cause=[["web"], ["stop", "exited", "down", "not running", "unreachable"]],
        actions=[frozenset({("restart_app", "web")})],
    ),
    Scenario(
        name="db_down",
        fault="db_down",
        question=COMPLAINT,
        cause=[["db", "database", "mysql"], ["stop", "exited", "down", "not running", "unreachable"]],
        actions=[frozenset({("restart_app", "db")})],
    ),
]
