"""Groq-hosted models through LangChain (function calling for structured output).

Retries: schema mistakes are shown back to the model; per-minute rate limits are waited out
using the server's own "try again in Xs" hint; a daily quota fails fast (LLMUnavailable).
Every call is recorded for per-turn usage accounting (app/llm/usage.py).
"""

import asyncio
import logging
import re
import time

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_groq import ChatGroq
from pydantic import ValidationError

from app.config import Settings
from app.llm.base import LLMError, LLMUnavailable, Message, Role, T
from app.llm.usage import Call, record

log = logging.getLogger(__name__)

MAX_RATE_LIMIT_WAIT = 65.0  # seconds; per-minute token windows reset within a minute


def _to_lc(system: str, messages: list[Message]) -> list[BaseMessage]:
    out: list[BaseMessage] = [SystemMessage(system)]
    for role, content in messages:
        out.append(HumanMessage(content) if role == "user" else AIMessage(content))
    return out


def _quota_exhausted(e: Exception) -> bool:
    """A daily quota (429 ... 'per day'), unlike a per-minute limit, won't clear by retrying."""
    text = str(e)
    return getattr(e, "status_code", None) == 429 and ("per day" in text or "(RPD)" in text)


_RETRY_IN = re.compile(r"try again in (?:(\d+)m)?([\d.]+)(ms|s)", re.I)


def _rate_limit_wait(e: Exception) -> float | None:
    """Seconds to wait for a per-minute limit, from Groq's message; None if not a rate limit."""
    if getattr(e, "status_code", None) != 429:
        return None
    m = _RETRY_IN.search(str(e))
    if not m:
        return 5.0
    minutes, value, unit = m.groups()
    seconds = float(value) / (1000 if unit == "ms" else 1) + 60 * int(minutes or 0)
    return min(seconds + 0.5, MAX_RATE_LIMIT_WAIT)


def _tokens(msg) -> tuple[int, int]:
    usage = getattr(msg, "usage_metadata", None) or {}
    return usage.get("input_tokens", 0), usage.get("output_tokens", 0)


class GroqLLM:
    def __init__(self, settings: Settings) -> None:
        if settings.groq_api_key is None:
            raise LLMError("GROQ_API_KEY is not set")
        common = dict(api_key=settings.groq_api_key, temperature=settings.llm_temperature,
                      timeout=settings.llm_timeout_seconds, max_retries=0)
        self._names = {"main": settings.llm_model, "fast": settings.llm_fast_model}
        self._models = {role: ChatGroq(model=name, **common) for role, name in self._names.items()}
        self._retries = settings.llm_max_retries

    async def _wait_or_raise(self, e: Exception, attempt: int, what: str) -> None:
        if _quota_exhausted(e):
            log.warning("LLM quota exhausted: %s", e)
            raise LLMUnavailable("the language model's daily quota is used up") from e
        wait = _rate_limit_wait(e)
        log.warning("LLM %s failed (attempt %s)%s: %s", what, attempt + 1,
                    f", waiting {wait:.1f}s for the rate limit" if wait else "", str(e)[:300])
        await asyncio.sleep(wait if wait is not None else 0.6 * 2 ** attempt)

    def _record(self, role: Role, kind: str, started: float, msg=None, ok: bool = True) -> None:
        p_tok, c_tok = _tokens(msg)
        record(Call(model=self._names[role], kind=kind, prompt_tokens=p_tok, completion_tokens=c_tok,
                    ms=int((time.perf_counter() - started) * 1000), ok=ok))

    async def structured(self, schema: type[T], system: str, messages: list[Message], *,
                         role: Role = "main") -> T:
        # gpt-oss on Groq: function calling is reliable, json_schema mode returned empty objects.
        runnable = self._models[role].with_structured_output(schema, method="function_calling",
                                                             include_raw=True)
        lc_messages = _to_lc(system, messages)
        last: Exception | None = None
        for attempt in range(self._retries + 1):
            started = time.perf_counter()
            try:
                out = await runnable.ainvoke(lc_messages)
            except Exception as e:  # network, rate limit, tool-call parse failures
                self._record(role, schema.__name__, started, ok=False)
                last = e
                await self._wait_or_raise(e, attempt, "structured call")
                continue
            raw, parsed, error = out.get("raw"), out.get("parsed"), out.get("parsing_error")
            try:
                if error is not None:
                    raise error
                result = parsed if isinstance(parsed, schema) else schema.model_validate(parsed)
            except ValidationError as e:
                self._record(role, schema.__name__, started, raw, ok=False)
                last = e
                # Show the model its mistake and ask again.
                lc_messages = [*lc_messages, HumanMessage(
                    f"Your previous answer did not match the schema: {e.errors()[:3]}. "
                    "Call the tool again with valid arguments.")]
                continue
            except Exception as e:  # e.g. the model answered in prose instead of calling the tool
                self._record(role, schema.__name__, started, raw, ok=False)
                last = e
                await self._wait_or_raise(e, attempt, "structured call")
                continue
            self._record(role, schema.__name__, started, raw)
            return result
        raise LLMError(f"structured output failed for {schema.__name__}: {last}") from last

    async def text(self, system: str, messages: list[Message], *, role: Role = "main") -> str:
        last: Exception | None = None
        for attempt in range(self._retries + 1):
            started = time.perf_counter()
            try:
                resp = await self._models[role].ainvoke(_to_lc(system, messages))
            except Exception as e:
                self._record(role, "text", started, ok=False)
                last = e
                await self._wait_or_raise(e, attempt, "text call")
                continue
            self._record(role, "text", started, resp)
            content = resp.content if isinstance(resp.content, str) else str(resp.content)
            if content.strip():
                return content.strip()
            last = LLMError("empty response")
        raise LLMError(f"text generation failed: {last}") from last
