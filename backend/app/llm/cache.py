"""Record/replay for LLM calls (evals and CI).

Key = model + role + schema + full prompt. A recording is a JSONL file of key -> answer, small
and diffable, committed with the eval cases:

    record mode   cache hit -> replay; miss -> call the model and append the answer
    replay mode   miss -> ReplayMiss (no network): a prompt changed, so re-record the eval

Re-running an unchanged eval costs nothing and gives identical answers; changing a prompt
misses the recording, so the eval measures the change. Never used for serving users.

Identifiers minted at run time (trip ids, PNRs, payment and hold ids) are masked in the key
only, like VCR-style matchers ignore volatile fields: the model still sees the real text, and a
booked conversation replays even though its PNRs differ on every run.
"""

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path

from pydantic import BaseModel

from app.llm.base import LLM, LLMError, Message, Role, T
from app.llm.usage import Call, record

_VOLATILE = re.compile(r"\bTRP-[A-Z0-9]{6}\b|\b(?:PAY|HB|H)-[0-9A-Fa-f]{6,12}\b|`[A-Z0-9]{6,10}`")


def _mask(text: str) -> str:
    return _VOLATILE.sub("<id>", text)


class ReplayMiss(LLMError):
    """Replay-only mode and this prompt isn't in the recording."""


class CachingLLM:
    def __init__(self, inner: LLM | None, path: Path, model_tag: str = "",
                 replay_only: bool = False, min_interval: float = 0.0) -> None:
        if inner is None and not replay_only:
            raise ValueError("recording needs a real LLM")
        self._inner = inner
        self._tag = model_tag
        self._path = path
        self.replay_only = replay_only
        self._entries: dict[str, str] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    self._entries[row["key"]] = row["value"]
        # Spacing between live calls when recording: stays under a per-minute token limit
        # instead of hitting it (on a free tier, rejected requests still use up the daily quota).
        self._min_interval = min_interval
        self._last_call = 0.0
        self.hits = 0
        self.misses = 0
        self.used: set[str] = set()

    def _key(self, kind: str, schema: type[BaseModel] | None, system: str, messages: list[Message],
             role: Role) -> str:
        blob = json.dumps({"tag": self._tag, "kind": kind, "role": role, "system": _mask(system),
                           "messages": [[r, _mask(c)] for r, c in messages],
                           "schema": schema.model_json_schema() if schema else None},
                          sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()[:32]

    def _lookup(self, key: str, label: str, role: Role) -> str | None:
        if key in self._entries:
            self.hits += 1
            self.used.add(key)
            record(Call(model=f"replay:{role}", kind=label, cached=True))
            return self._entries[key]
        self.misses += 1
        if self.replay_only:
            raise ReplayMiss(f"no recording for this {label} prompt: re-record the eval")
        return None

    def _store(self, key: str, value: str, label: str) -> None:
        self._entries[key] = value
        self.used.add(key)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"key": key, "kind": label, "value": value}, ensure_ascii=False) + "\n")

    async def _pace(self) -> None:
        wait = self._last_call + self._min_interval - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_call = time.monotonic()

    def prune(self) -> int:
        """Rewrite the recording with only the entries this run used (drop stale prompts)."""
        stale = len(self._entries) - len(self.used)
        keep = {k: v for k, v in self._entries.items() if k in self.used}
        with self._path.open("w", encoding="utf-8") as f:
            for k, v in keep.items():
                f.write(json.dumps({"key": k, "value": v}, ensure_ascii=False) + "\n")
        self._entries = keep
        return stale

    async def structured(self, schema: type[T], system: str, messages: list[Message], *,
                         role: Role = "main") -> T:
        key = self._key("structured", schema, system, messages, role)
        if (hit := self._lookup(key, schema.__name__, role)) is not None:
            return schema.model_validate_json(hit)
        await self._pace()
        result = await self._inner.structured(schema, system, messages, role=role)
        self._store(key, result.model_dump_json(), schema.__name__)
        return result

    async def text(self, system: str, messages: list[Message], *, role: Role = "main") -> str:
        key = self._key("text", None, system, messages, role)
        if (hit := self._lookup(key, "text", role)) is not None:
            return json.loads(hit)
        await self._pace()
        result = await self._inner.text(system, messages, role=role)
        self._store(key, json.dumps(result, ensure_ascii=False), "text")
        return result
