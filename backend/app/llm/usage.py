"""Per-turn LLM accounting: how many calls, which model, tokens and latency.

A contextvar collects calls made anywhere below `track()` (the agents don't need to know).
The API reports it per turn, evals aggregate it, and tracing exports it.
"""

import contextvars
from contextlib import contextmanager
from dataclasses import dataclass, field


@dataclass
class Call:
    model: str
    kind: str            # schema name for structured calls, "text" otherwise
    prompt_tokens: int = 0
    completion_tokens: int = 0
    ms: int = 0
    cached: bool = False
    ok: bool = True


@dataclass
class Usage:
    calls: list[Call] = field(default_factory=list)

    @property
    def live_calls(self) -> int:
        return sum(1 for c in self.calls if not c.cached)

    @property
    def tokens(self) -> int:
        return sum(c.prompt_tokens + c.completion_tokens for c in self.calls if not c.cached)

    @property
    def llm_ms(self) -> int:
        return sum(c.ms for c in self.calls)

    def summary(self) -> dict:
        return {"calls": len(self.calls), "live_calls": self.live_calls, "tokens": self.tokens,
                "llm_ms": self.llm_ms, "failed": sum(1 for c in self.calls if not c.ok)}


_current: contextvars.ContextVar[Usage | None] = contextvars.ContextVar("llm_usage", default=None)


@contextmanager
def track():
    """Collect calls made inside; nested trackers also report to the enclosing one
    (a turn's usage goes to the API response and to an eval's total)."""
    parent = _current.get()
    usage = Usage()
    token = _current.set(usage)
    try:
        yield usage
    finally:
        _current.reset(token)
        if parent is not None:
            parent.calls.extend(usage.calls)


def record(call: Call) -> None:
    usage = _current.get()
    if usage is not None:
        usage.calls.append(call)
