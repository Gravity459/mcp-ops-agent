"""MCP Ops Agent: a LangGraph agent that uses the MCP server's tools.

Usage:
    uv run agent/ops_agent.py "my site is slow"   # one question
    uv run agent/ops_agent.py                      # chat mode

The agent starts server/server.py over stdio (MCP client), investigates,
explains the root cause, and pauses for your approval before any action.
"""

import asyncio
import os
import sys
import uuid
import warnings
from pathlib import Path

from dotenv import load_dotenv
from fastmcp import Client
from fastmcp.client.transports import PythonStdioTransport
from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware

warnings.filterwarnings("ignore", message=".*langchain.mcp.*beta")  # known, accepted
from langchain.mcp import MCPAdapter  # noqa: E402
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from prompts import SYSTEM_PROMPT

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "server" / "server.py"
DEFAULT_MODEL = "gemini-3.5-flash-lite"

# Tools the agent may use. ping/wake_up are left out (no ops value, just noise).
AGENT_TOOLS = {"list_apps", "get_metrics", "get_logs", "detect_anomalies",
               "restart_app", "clear_cache", "get_audit_log"}
# Tools that change the live site: the run pauses for a human before these.
ACTION_TOOLS = {"restart_app", "clear_cache"}
MAX_STEPS = 25  # hard stop on the think -> tool -> think loop


APPROVAL_NOTE = ("Calling this pauses for the user's approval; the action runs only if they "
                 "approve. Just call it when you have decided on the fix; do not ask in text first.")


def pre_confirmed(t):
    """Give the agent an action tool with confirm always true.

    The approval pause (HumanInTheLoopMiddleware) is the real safety catch here.
    Without this, the model sometimes sent confirm=false, got 'needs confirmation'
    back, and stopped without fixing anything (eval db_down, 10 Dec).
    """
    schema = t.args_schema if isinstance(t.args_schema, dict) else t.args_schema.model_json_schema()
    schema = {**schema, "properties": {k: v for k, v in schema.get("properties", {}).items()
                                       if k != "confirm"}}

    async def call(**kwargs):
        kwargs.pop("confirm", None)
        return await t.ainvoke({**kwargs, "confirm": True})

    description = (t.description or "").split("SAFETY:")[0].strip()
    return StructuredTool(name=t.name, description=f"{description}\n\n{APPROVAL_NOTE}",
                          args_schema=schema, coroutine=call)


def select_tools(tools: list) -> list:
    return [pre_confirmed(t) if t.name in ACTION_TOOLS else t
            for t in tools if t.name in AGENT_TOOLS]


def approval_rules() -> dict:
    """Pause before every action tool; read tools run without asking."""
    return {name: ({"allowed_decisions": ["approve", "reject"]} if name in ACTION_TOOLS
                   else False)
            for name in sorted(AGENT_TOOLS)}


def make_model():
    from langchain_google_genai import ChatGoogleGenerativeAI

    key = os.getenv("GEMINI_API_KEY")
    if not key:
        sys.exit("GEMINI_API_KEY is missing. Add it to .env (see .env.example).")
    return ChatGoogleGenerativeAI(
        model=os.getenv("OPS_AGENT_MODEL", DEFAULT_MODEL),
        google_api_key=key,
        max_retries=2,
    )


def build_agent(model, tools):
    return create_agent(
        model=model,
        tools=tools,
        system_prompt=SYSTEM_PROMPT,
        middleware=[HumanInTheLoopMiddleware(interrupt_on=approval_rules())],
        checkpointer=InMemorySaver(),  # needed to pause and resume a run
    )


def ask_terminal(request: dict) -> dict:
    """Show one pending action and turn the user's y/n into a decision."""
    args = ", ".join(f"{k}={v}" for k, v in request["args"].items())
    try:
        answer = input(f"\n  APPROVE {request['name']}({args})? [y/N] ").strip().lower()
    except EOFError:  # no one at the keyboard: never approve by default
        answer = ""
    if answer in ("y", "yes"):
        return {"type": "approve"}
    return {"type": "reject", "message": "The user rejected this action."}


def print_steps(messages: list, seen: int) -> int:
    """Print tool calls and results that are new since the last print."""
    for m in messages[seen:]:
        if isinstance(m, AIMessage):
            for call in m.tool_calls:
                args = ", ".join(f"{k}={v}" for k, v in call["args"].items())
                print(f"  -> {call['name']}({args})")
        elif isinstance(m, ToolMessage):
            text = " ".join(_text(m.content).split())
            print(f"     {text[:160]}{'...' if len(text) > 160 else ''}")
    return len(messages)


def _text(content) -> str:
    """Message content as plain text (models and tools may return blocks)."""
    if isinstance(content, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return str(content)


def final_text(messages: list) -> str:
    for m in reversed(messages):
        if isinstance(m, AIMessage) and not m.tool_calls:
            return _text(m.content).strip()
    return ""


async def ask_agent(agent, question: str, thread_id: str, approve=ask_terminal) -> str:
    """One user turn: run, pause for approvals as often as needed, return the answer."""
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": MAX_STEPS}
    state = await agent.aget_state(config)
    seen = len(state.values.get("messages", [])) if state.values else 0

    result = await agent.ainvoke({"messages": [{"role": "user", "content": question}]},
                                 config=config, version="v2")
    seen = print_steps(result.value["messages"], seen)
    while result.interrupts:
        decisions = [approve(req)
                     for intr in result.interrupts
                     for req in intr.value["action_requests"]]
        result = await agent.ainvoke(Command(resume={"decisions": decisions}),
                                     config=config, version="v2")
        seen = print_steps(result.value["messages"], seen)
    return final_text(result.value["messages"])


def server_transport() -> PythonStdioTransport:
    # The MCP server does not need the LLM key, so it does not get it.
    env = {k: v for k, v in os.environ.items() if k != "GEMINI_API_KEY"}
    return PythonStdioTransport(SERVER, cwd=str(ROOT), env=env, python_cmd=sys.executable)


async def main(argv: list[str]) -> None:
    load_dotenv(ROOT / ".env")
    model = make_model()
    async with MCPAdapter(Client(server_transport())) as adapter:
        agent = build_agent(model, select_tools(await adapter.list_tools()))
        thread_id = str(uuid.uuid4())
        if argv:
            print(await ask_agent(agent, " ".join(argv), thread_id))
            return
        print("MCP Ops Agent. Describe the problem (empty line to quit).")
        while question := input("\nyou> ").strip():
            print("\n" + await ask_agent(agent, question, thread_id))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
