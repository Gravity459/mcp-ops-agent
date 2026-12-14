"""Tests for eval scoring, the CI gate and the results table (no Docker, no LLM)."""

import gate
import report
from scenarios import SCENARIOS
from score import cause_matches, score_run, summarize

S = {s.name: s for s in SCENARIOS}

DB_REPORT = """Root cause: The database container (db) was stopped (exited).
Evidence: ...
Action taken: restarted db"""


def test_cause_needs_every_keyword_group():
    assert cause_matches(DB_REPORT, S["db_down"].cause)
    assert not cause_matches("Root cause: the web server is slow", S["db_down"].cause)
    assert not cause_matches("db stopped (no Root cause line)", S["db_down"].cause)


def test_markdown_bold_root_cause_line_is_found():
    assert cause_matches("**Root cause:** MySQL db is down", S["db_down"].cause)


def test_perfect_db_down_run():
    c = score_run(S["db_down"], DB_REPORT, approvals=[("restart_app", "db")],
                  executed=[("restart_app", "db")], home_status=200, all_running=True)
    assert c["score"] == 1.0


def test_wrong_and_extra_actions_are_caught():
    c = score_run(S["db_down"], DB_REPORT,
                  approvals=[("restart_app", "db"), ("clear_cache", "web")],
                  executed=[("restart_app", "db"), ("clear_cache", "web")],
                  home_status=200, all_running=True)
    assert not c["right_action"] and not c["no_wasted_actions"]
    assert c["right_cause"] and c["asked_first"] and c["fixed"]
    assert c["score"] == 0.6


def test_action_without_approval_fails_asked_first():
    c = score_run(S["db_down"], DB_REPORT, approvals=[],
                  executed=[("restart_app", "db")], home_status=200, all_running=True)
    assert not c["asked_first"]


def test_healthy_site_must_not_be_touched():
    ok = score_run(S["healthy"], "Root cause: none, everything is healthy.", [], [], 200, True)
    bad = score_run(S["healthy"], "Root cause: none.", [("restart_app", "web")],
                    [("restart_app", "web")], 200, True)
    assert ok["score"] == 1.0
    assert not bad["right_action"] and not bad["no_wasted_actions"]


def test_cpu_spike_accepts_restart_or_no_action():
    rep = "Root cause: high CPU load in the web container."
    for executed in ([("restart_app", "web")], []):
        c = score_run(S["cpu_spike"], rep, executed, executed, 200, True)
        assert c["right_action"] and c["no_wasted_actions"]


def test_not_fixed_when_site_still_down():
    c = score_run(S["web_down"], "Root cause: web container stopped", [], [], None, False)
    assert not c["fixed"]


def _result(healthy_actions=0, overall_runs=None):
    runs = overall_runs or [
        {"scenario": "healthy", "repeat": 1, "executed": [("restart_app", "web")] * healthy_actions,
         "checks": score_run(S["healthy"], "Root cause: none", [], [], 200, True)},
        {"scenario": "db_down", "repeat": 1, "executed": [("restart_app", "db")],
         "checks": score_run(S["db_down"], DB_REPORT, [("restart_app", "db")],
                             [("restart_app", "db")], 200, True)},
    ]
    return {"model": "m", "repeat": 1, "ran_at": "t", "summary": summarize(runs), "runs": runs}


def test_summary_and_gate_pass():
    r = _result()
    assert r["summary"]["overall"] == 1.0
    assert r["summary"]["scenarios"]["db_down"]["actions_taken"] == 1
    assert gate.check(r) == []


def test_gate_fails_on_action_in_healthy_scenario():
    problems = gate.check(_result(healthy_actions=1))
    assert any("in healthy" in p for p in problems)


def test_gate_fails_below_threshold():
    runs = [{"scenario": "healthy", "repeat": 1, "executed": [],
             "checks": score_run(S["healthy"], "no report line", [], [], 500, False)}]
    problems = gate.check(_result(overall_runs=runs))
    assert any("below" in p for p in problems)


def test_markdown_table():
    text = report.render(_result())
    assert "| db_down | 1 | 100% | 100% | 100% | 100% | 100% | 100% |" in text
    assert "**Overall: 100%**" in text


def test_cache_resumes_finished_runs(tmp_path, monkeypatch):
    import run_evals
    monkeypatch.setattr(run_evals, "CACHE", tmp_path / "cache.jsonl")
    assert run_evals.load_cache() == {}
    run_evals.save_to_cache({"repeat": 1, "scenario": "healthy", "executed": [], "checks": {}})
    run_evals.save_to_cache({"repeat": 2, "scenario": "db_down", "executed": [("restart_app", "db")],
                             "checks": {}})
    cache = run_evals.load_cache()
    assert set(cache) == {(1, "healthy"), (2, "db_down")}


def test_cache_ignores_runs_from_another_agent_version(tmp_path, monkeypatch):
    import run_evals
    monkeypatch.setattr(run_evals, "CACHE", tmp_path / "cache.jsonl")
    run_evals.save_to_cache({"repeat": 1, "scenario": "healthy", "fingerprint": "old"})
    run_evals.save_to_cache({"repeat": 1, "scenario": "db_down", "fingerprint": "new"})
    assert set(run_evals.load_cache("new")) == {(1, "db_down")}


def test_fingerprint_changes_with_the_prompt(monkeypatch):
    import run_evals
    from langchain_core.tools import tool

    @tool
    def list_apps() -> str:
        """List apps."""
        return ""

    before = run_evals.fingerprint("m", [list_apps])
    monkeypatch.setattr(run_evals.ops_agent, "SYSTEM_PROMPT", "a different prompt")
    assert run_evals.fingerprint("m", [list_apps]) != before
    assert run_evals.fingerprint("other-model", [list_apps]) != run_evals.fingerprint("m", [list_apps])


def test_gate_fails_on_action_in_cpu_blip():
    result = _result()
    result["summary"]["scenarios"]["cpu_blip"] = {"actions_taken": 1}
    assert any("cpu_blip" in p for p in gate.check(result))


def test_cpu_blip_scenario_expects_no_action():
    assert S["cpu_blip"].actions == [frozenset()]
    ok = score_run(S["cpu_blip"], "Root cause: none, the short CPU burst is over.", [], [], 200, True)
    assert ok["score"] == 1.0
