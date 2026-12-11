"""Agent tests with a scripted fake model and fake tools (no LLM, no Docker)."""

import asyncio
import sys
from pathlib import Path

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import ops_agent  # noqa: E402


class ScriptedModel(GenericFakeChatModel):
    """Replays a fixed list of AI messages; ignores tool binding."""

    def bind_tools(self, tools, **kwargs):
        return self


calls = []


@tool
def list_apps() -> str:
    """List apps."""
    calls.append("list_apps")
    return "db: exited, web: running"


@tool
def restart_app(app: str, confirm: bool = False) -> str:
    """Restart an app."""
    calls.append(f"restart_app:{app}:{confirm}")
    return "ok, healthy in 6 s"


@tool
def ping() -> str:
    """Ping."""
    return "pong"


def scripted_run(restart_args=None):
    args = restart_args if restart_args is not None else {"app": "db", "confirm": True}
    return ScriptedModel(messages=iter([
        AIMessage(content="", tool_calls=[{"name": "list_apps", "args": {}, "id": "1"}]),
        AIMessage(content="", tool_calls=[
            {"name": "restart_app", "args": args, "id": "2"}]),
        AIMessage(content="Root cause: db stopped.\nAction taken: see above."),
    ]))


def run(approve, restart_args=None):
    calls.clear()
    tools = ops_agent.select_tools([list_apps, restart_app])
    agent = ops_agent.build_agent(scripted_run(restart_args), tools)
    return asyncio.run(ops_agent.ask_agent(agent, "my site is down", "t1", approve=approve))


def test_only_ops_tools_are_given_to_the_agent():
    names = [t.name for t in ops_agent.select_tools([list_apps, restart_app, ping])]
    assert names == ["list_apps", "restart_app"]


def test_only_action_tools_need_approval():
    rules = ops_agent.approval_rules()
    assert {n for n, r in rules.items() if r} == {"restart_app", "clear_cache"}
    assert rules["restart_app"] == {"allowed_decisions": ["approve", "reject"]}


def test_approved_action_runs():
    seen = []
    answer = run(lambda req: seen.append(req) or {"type": "approve"})
    assert seen[0]["name"] == "restart_app" and seen[0]["args"] == {"app": "db", "confirm": True}
    assert calls == ["list_apps", "restart_app:db:True"]
    assert answer.startswith("Root cause: db stopped.")


def test_rejected_action_never_runs():
    run(lambda req: {"type": "reject", "message": "no"})
    assert calls == ["list_apps"]  # restart_app was never executed


def test_read_tools_do_not_ask():
    asked = []
    run(lambda req: asked.append(req["name"]) or {"type": "approve"})
    assert asked == ["restart_app"]


def test_final_text_handles_content_blocks():
    msgs = [AIMessage(content=[{"type": "text", "text": "Root cause: x"}])]
    assert ops_agent.final_text(msgs) == "Root cause: x"


def test_action_tools_hide_the_confirm_flag():
    wrapped = {t.name: t for t in ops_agent.select_tools([list_apps, restart_app])}
    assert "confirm" not in wrapped["restart_app"].args
    assert "approval" in wrapped["restart_app"].description


def test_approved_action_runs_even_if_model_sends_confirm_false():
    # db_down eval bug (10 Dec): model sent confirm=false and nothing was fixed.
    run(lambda req: {"type": "approve"}, restart_args={"app": "db", "confirm": False})
    assert calls == ["list_apps", "restart_app:db:True"]


def test_approved_action_runs_without_confirm_arg():
    run(lambda req: {"type": "approve"}, restart_args={"app": "db"})
    assert calls == ["list_apps", "restart_app:db:True"]
