"""A scripted chat model that also streams, for tests without an LLM."""

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult


class StreamingScriptedModel(BaseChatModel):
    """Replays a fixed list of AI messages; text streams word by word."""

    script: list

    @property
    def _llm_type(self) -> str:
        return "scripted-stream"

    def bind_tools(self, tools, **kwargs):
        return self

    def _next(self) -> AIMessage:
        return self.script.pop(0)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=self._next())])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        msg = self._next()
        words = msg.content.split(" ") if msg.content else []
        for i, w in enumerate(words):
            yield ChatGenerationChunk(message=AIMessageChunk(
                content=w if i == 0 else " " + w, id=msg.id))
        if msg.tool_calls:
            yield ChatGenerationChunk(message=AIMessageChunk(
                content="", id=msg.id,
                tool_call_chunks=[{"name": c["name"], "args": __import__("json").dumps(c["args"]),
                                   "id": c["id"], "index": i}
                                  for i, c in enumerate(msg.tool_calls)]))
