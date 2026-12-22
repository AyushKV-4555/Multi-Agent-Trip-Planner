"""Scripted LLM for tests and offline runs.

Register a response per schema (an object, a callable taking the messages, or an exception).
Text calls return a fixed string unless scripted. Every call is recorded for assertions.
"""

from collections import defaultdict, deque
from collections.abc import Callable
from typing import Any

from app.llm.base import LLMError, Message, Role, T

Response = Any  # BaseModel instance | Callable[[list[Message]], BaseModel] | Exception


class ScriptedLLM:
    def __init__(self, text_reply: str | Exception | None = None) -> None:
        self._structured: dict[str, deque[Response]] = defaultdict(deque)
        self._text_reply = text_reply
        self.calls: list[tuple[str, str, list[Message]]] = []

    def script(self, schema: type, *responses: Response) -> "ScriptedLLM":
        self._structured[schema.__name__].extend(responses)
        return self

    async def structured(self, schema: type[T], system: str, messages: list[Message], *,
                         role: Role = "main") -> T:
        self.calls.append((schema.__name__, system, list(messages)))
        queue = self._structured.get(schema.__name__)
        if not queue:
            raise LLMError(f"no scripted response for {schema.__name__}")
        resp = queue.popleft() if len(queue) > 1 else queue[0]
        if isinstance(resp, Exception):
            raise resp
        if isinstance(resp, Callable) and not isinstance(resp, type):
            resp = resp(messages)
        return resp

    async def text(self, system: str, messages: list[Message], *, role: Role = "main") -> str:
        self.calls.append(("text", system, list(messages)))
        if isinstance(self._text_reply, Exception):
            raise self._text_reply
        if self._text_reply is None:
            raise LLMError("no scripted text reply")
        return self._text_reply
