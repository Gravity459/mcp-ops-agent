"""Chat page for the MCP Ops Agent: token streaming over SSE + in-chat approvals.

    uv run uvicorn web.app:app        # then open http://localhost:8000

Flow: POST /api/chat streams one agent turn as Server-Sent Events. If the
agent wants to run an action, the stream sends an "approval" event and ends.
The page shows Approve / Reject, then POST /api/resume streams the rest.
One MCP connection is opened at startup and shared by every chat.
"""

import asyncio
import json
import logging
import re
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "agent")]

import ops_agent  # noqa: E402
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage  # noqa: E402
from langgraph.types import Command  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
log = logging.getLogger("mcp-ops-agent.web")
THREAD_ID = r"^[A-Za-z0-9-]{8,64}$"


class ChatIn(BaseModel):
    thread_id: str = Field(pattern=THREAD_ID)
    message: str = Field(min_length=1, max_length=2000)


class ResumeIn(BaseModel):
    thread_id: str = Field(pattern=THREAD_ID)
    decision: str = Field(pattern=r"^(approve|reject)$")


def sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def friendly_error(e: Exception) -> str:
    text = str(e)
    if "503" in text or "UNAVAILABLE" in text:
        return "The AI model is busy right now. Please try again in a minute."
    if "429" in text or "RESOURCE_EXHAUSTED" in text:
        return "The AI model's free quota is used up for now. Please try again later."
    return "Something went wrong while answering. Please try again."


def short(value, limit: int = 300) -> str:
    text = " ".join(ops_agent._text(value).split())
    return text if len(text) <= limit else text[:limit] + "..."


async def stream_turn(agent, payload, thread_id: str):
    """Run (or resume) the agent and turn its stream into SSE events.

    Events: token {id, text} · tool {id, name, args} · tool_result {id, name, ok, preview}
            approval {requests: [{name, args}]} · error {message} · done {}
    """
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": ops_agent.MAX_STEPS}
    try:
        async for part in agent.astream(payload, config, stream_mode=["messages", "updates"],
                                        version="v2"):
            kind, data = part["type"], part["data"]
            if kind == "messages":
                msg, meta = data
                if isinstance(msg, AIMessageChunk) and meta.get("langgraph_node") == "model":
                    text = ops_agent._text(msg.content)
                    if text:
                        yield sse("token", {"id": msg.id, "text": text})
            elif kind == "updates":
                for node, update in (data or {}).items():
                    if node == "__interrupt__":
                        requests = [{"name": r["name"], "args": r["args"]}
                                    for intr in update for r in intr.value["action_requests"]]
                        yield sse("approval", {"requests": requests})
                        continue
                    for m in (update or {}).get("messages", []) if isinstance(update, dict) else []:
                        if node == "model" and isinstance(m, AIMessage):
                            for call in m.tool_calls:
                                yield sse("tool", {"id": call["id"], "name": call["name"],
                                                   "args": call["args"]})
                        elif node == "tools" and isinstance(m, ToolMessage):
                            yield sse("tool_result", {"id": m.tool_call_id, "name": m.name,
                                                      "ok": m.status != "error",
                                                      "preview": short(m.content)})
    except asyncio.CancelledError:  # the browser went away
        raise
    except Exception as e:  # never leak details (or keys) to the page
        log.exception("agent run failed (thread %s)", thread_id)
        yield sse("error", {"message": friendly_error(e)})
    yield sse("done", {})


def create_app(setup=None) -> FastAPI:
    """setup: async context manager that yields a ready agent (tests pass a fake one)."""

    @asynccontextmanager
    async def real_setup():
        from dotenv import load_dotenv
        from fastmcp import Client

        load_dotenv(ROOT / ".env")
        model = ops_agent.make_model()
        async with ops_agent.MCPAdapter(Client(ops_agent.server_transport())) as adapter:
            yield ops_agent.build_agent(model, ops_agent.select_tools(await adapter.list_tools()))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            app.state.agent = await stack.enter_async_context((setup or real_setup)())
            app.state.busy = set()  # threads with a run in progress
            yield

    app = FastAPI(title="MCP Ops Agent", lifespan=lifespan)

    def streaming(thread_id: str, payload):
        if thread_id in app.state.busy:
            raise HTTPException(409, "This chat is still answering.")
        app.state.busy.add(thread_id)

        async def body():
            try:
                async for chunk in stream_turn(app.state.agent, payload, thread_id):
                    yield chunk
            finally:
                app.state.busy.discard(thread_id)

        return StreamingResponse(body(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})

    async def pending_requests(thread_id: str) -> list:
        state = await app.state.agent.aget_state({"configurable": {"thread_id": thread_id}})
        return [r for intr in (state.interrupts or ()) for r in intr.value["action_requests"]]

    @app.post("/api/chat")
    async def chat(body: ChatIn):
        if await pending_requests(body.thread_id):
            raise HTTPException(409, "Approve or reject the pending action first.")
        message = re.sub(r"\s+\n", "\n", body.message).strip()
        if not message:
            raise HTTPException(422, "Message is empty.")
        return streaming(body.thread_id, {"messages": [{"role": "user", "content": message}]})

    @app.post("/api/resume")
    async def resume(body: ResumeIn):
        requests = await pending_requests(body.thread_id)
        if not requests:
            raise HTTPException(409, "Nothing is waiting for approval.")
        decision = ({"type": "approve"} if body.decision == "approve" else
                    {"type": "reject", "message": "The user rejected this action."})
        return streaming(body.thread_id, Command(resume={"decisions": [decision] * len(requests)}))

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


app = create_app()
