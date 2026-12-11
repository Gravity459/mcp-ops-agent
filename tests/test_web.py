"""Chat page backend tests: scripted streaming model, fake tools (no LLM, no Docker)."""

import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "agent")]

import ops_agent  # noqa: E402
from fake_stream_model import StreamingScriptedModel  # noqa: E402
from test_agent import calls, list_apps, restart_app  # noqa: E402
from web.app import create_app  # noqa: E402

TID = "test-thread-0001"


def script():
    return [
        AIMessage(content="", tool_calls=[{"name": "list_apps", "args": {}, "id": "c1"}]),
        AIMessage(content="The db is down. Restarting it.",
                  tool_calls=[{"name": "restart_app", "args": {"app": "db"}, "id": "c2"}]),
        AIMessage(content="Root cause: db stopped.\nResult: site is back."),
    ]


def client_for(model):
    @asynccontextmanager
    async def setup():
        yield ops_agent.build_agent(model, ops_agent.select_tools([list_apps, restart_app]))
    calls.clear()
    return TestClient(create_app(setup))


def events(resp) -> list[tuple[str, dict]]:
    out = []
    for block in resp.text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def kinds(evs):
    return [e for e, _ in evs]


@pytest.fixture
def client():
    with client_for(StreamingScriptedModel(script=script())) as c:
        yield c


def test_chat_streams_tools_tokens_then_pauses_for_approval(client):
    r = client.post("/api/chat", json={"thread_id": TID, "message": "my site is down"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evs = events(r)
    k = kinds(evs)
    assert k[0] == "tool" and evs[0][1]["name"] == "list_apps"
    assert k.index("tool_result") < k.index("token") < k.index("approval")
    assert "".join(d["text"] for e, d in evs if e == "token") == "The db is down. Restarting it."
    assert evs[k.index("approval")][1] == {"requests": [{"name": "restart_app", "args": {"app": "db"}}]}
    assert k[-1] == "done"
    assert calls == ["list_apps"]  # nothing ran before approval


def test_approve_runs_the_action_and_streams_the_answer(client):
    client.post("/api/chat", json={"thread_id": TID, "message": "my site is down"})
    evs = events(client.post("/api/resume", json={"thread_id": TID, "decision": "approve"}))
    assert calls == ["list_apps", "restart_app:db:True"]
    assert ("tool_result" in kinds(evs)) and kinds(evs)[-1] == "done"
    text = "".join(d["text"] for e, d in evs if e == "token")
    assert text == "Root cause: db stopped.\nResult: site is back."


def test_reject_never_runs_the_action(client):
    client.post("/api/chat", json={"thread_id": TID, "message": "my site is down"})
    evs = events(client.post("/api/resume", json={"thread_id": TID, "decision": "reject"}))
    assert calls == ["list_apps"]
    assert kinds(evs)[-1] == "done"


def test_resume_without_a_pending_action_is_refused(client):
    r = client.post("/api/resume", json={"thread_id": TID, "decision": "approve"})
    assert r.status_code == 409


def test_new_message_while_approval_is_pending_is_refused(client):
    client.post("/api/chat", json={"thread_id": TID, "message": "my site is down"})
    r = client.post("/api/chat", json={"thread_id": TID, "message": "hello?"})
    assert r.status_code == 409 and "pending" in r.json()["detail"]


@pytest.mark.parametrize("body", [
    {"thread_id": "bad id!", "message": "hi"},
    {"thread_id": TID, "message": ""},
    {"thread_id": TID, "message": "x" * 2001},
])
def test_bad_input_is_rejected(client, body):
    assert client.post("/api/chat", json=body).status_code == 422


def test_bad_decision_is_rejected(client):
    r = client.post("/api/resume", json={"thread_id": TID, "decision": "maybe"})
    assert r.status_code == 422


class BrokenModel(StreamingScriptedModel):
    def _stream(self, *a, **k):
        raise RuntimeError("503 UNAVAILABLE secret-key-AIzaXYZ")
        yield  # pragma: no cover


def test_model_error_becomes_a_friendly_event_without_details():
    with client_for(BrokenModel(script=[])) as c:
        r = c.post("/api/chat", json={"thread_id": TID, "message": "hi"})
    evs = events(r)
    assert kinds(evs) == ["error", "done"]
    assert "busy" in evs[0][1]["message"] and "AIza" not in r.text


def test_page_and_assets_are_served(client):
    page = client.get("/")
    assert page.status_code == 200 and "MCP Ops Agent" in page.text
    for asset in ("/static/app.js", "/static/style.css"):
        assert client.get(asset).status_code == 200
