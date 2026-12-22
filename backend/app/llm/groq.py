"""Groq-hosted models through LangChain (function calling for structured output)."""

import asyncio
import logging

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from pydantic import ValidationError

from app.config import Settings
from app.llm.base import LLMError, LLMUnavailable, Message, Role, T

log = logging.getLogger(__name__)


def _to_lc(system: str, messages: list[Message]) -> list[BaseMessage]:
    out: list[BaseMessage] = [SystemMessage(system)]
    for role, content in messages:
        out.append(HumanMessage(content) if role == "user" else AIMessage(content))
    return out


def _quota_exhausted(e: Exception) -> bool:
    """A daily quota (429 ... 'per day'), unlike a per-minute limit, won't clear by retrying."""
    text = str(e)
    return getattr(e, "status_code", None) == 429 and ("per day" in text or "(RPD)" in text)


class GroqLLM:
    def __init__(self, settings: Settings) -> None:
        if settings.groq_api_key is None:
            raise LLMError("GROQ_API_KEY is not set")
        common = dict(api_key=settings.groq_api_key, temperature=settings.llm_temperature,
                      timeout=settings.llm_timeout_seconds, max_retries=1)
        self._models = {
            "main": ChatGroq(model=settings.llm_model, **common),
            "fast": ChatGroq(model=settings.llm_fast_model, **common),
        }
        self._retries = settings.llm_max_retries

    async def structured(self, schema: type[T], system: str, messages: list[Message], *,
                         role: Role = "main") -> T:
        # gpt-oss on Groq: function calling is reliable, json_schema mode returned empty objects.
        runnable = self._models[role].with_structured_output(schema, method="function_calling")
        lc_messages = _to_lc(system, messages)
        last: Exception | None = None
        for attempt in range(self._retries + 1):
            try:
                result = await runnable.ainvoke(lc_messages)
                if isinstance(result, schema):
                    return result
                return schema.model_validate(result)
            except ValidationError as e:
                last = e
                # Show the model its mistake and ask again.
                lc_messages = [*lc_messages, HumanMessage(
                    f"Your previous answer did not match the schema: {e.errors()[:3]}. "
                    "Call the tool again with valid arguments.")]
            except Exception as e:  # network, rate limit, tool-call parse failures
                if _quota_exhausted(e):
                    log.warning("LLM quota exhausted: %s", e)
                    raise LLMUnavailable("the language model's daily quota is used up") from e
                last = e
                log.warning("LLM structured call failed (attempt %s): %s", attempt + 1, e)
                await asyncio.sleep(0.6 * 2 ** attempt)
        raise LLMError(f"structured output failed for {schema.__name__}: {last}") from last

    async def text(self, system: str, messages: list[Message], *, role: Role = "main") -> str:
        last: Exception | None = None
        for attempt in range(self._retries + 1):
            try:
                resp = await self._models[role].ainvoke(_to_lc(system, messages))
                content = resp.content if isinstance(resp.content, str) else str(resp.content)
                if content.strip():
                    return content.strip()
                last = LLMError("empty response")
            except Exception as e:
                if _quota_exhausted(e):
                    log.warning("LLM quota exhausted: %s", e)
                    raise LLMUnavailable("the language model's daily quota is used up") from e
                last = e
                log.warning("LLM text call failed (attempt %s): %s", attempt + 1, e)
                await asyncio.sleep(0.6 * 2 ** attempt)
        raise LLMError(f"text generation failed: {last}") from last
