"""LLM port. Agents depend on this interface; tests use a scripted fake."""

from typing import Literal, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
Role = Literal["main", "fast"]
Message = tuple[Literal["user", "assistant"], str]


class LLMError(Exception):
    """The model could not produce a usable answer (after retries). Callers must degrade."""


class LLMUnavailable(LLMError):
    """The provider refuses for a while (e.g. a daily quota): retrying now won't help."""


class LLM(Protocol):
    async def structured(self, schema: type[T], system: str, messages: list[Message], *,
                         role: Role = "main") -> T: ...

    async def text(self, system: str, messages: list[Message], *, role: Role = "main") -> str: ...
