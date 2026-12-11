"""Turn evals/results/latest.json into a small markdown table."""

import json
import sys
from pathlib import Path

from score import CHECKS

LABELS = {"right_cause": "Right cause", "right_action": "Right action",
          "asked_first": "Asked first", "fixed": "Fixed", "no_wasted_actions": "No wasted actions"}


def pct(x: float) -> str:
    return f"{round(x * 100)}%"


def render(result: dict) -> str:
    s = result["summary"]
    head = "| Scenario | Runs | " + " | ".join(LABELS[c] for c in CHECKS) + " | Score |"
    sep = "|" + "---|" * (len(CHECKS) + 3)
    rows = [f"| {name} | {r['runs']} | " + " | ".join(pct(r[c]) for c in CHECKS)
            + f" | {pct(r['score'])} |" for name, r in s["scenarios"].items()]
    return "\n".join([
        f"Model: `{result['model']}` · {result['repeat']} repeats · run {result['ran_at']}",
        "",
        head, sep, *rows,
        "",
        f"**Overall: {pct(s['overall'])}**",
    ]) + "\n"


def write_markdown(result: dict, path: Path) -> None:
    path.write_text(render(result))


if __name__ == "__main__":
    root = Path(__file__).resolve().parent / "results"
    result = json.loads((root / "latest.json").read_text())
    text = render(result)
    if "--check" in sys.argv:  # CI: the .md must match the .json
        if (root / "latest.md").read_text() != text:
            sys.exit("evals/results/latest.md is out of date: run `uv run evals/report.py`")
        print("latest.md is up to date")
    else:
        (root / "latest.md").write_text(text)
        print(text)
