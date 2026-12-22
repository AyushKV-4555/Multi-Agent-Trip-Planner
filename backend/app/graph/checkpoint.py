"""Checkpointers: where conversation state lives between messages.

Postgres (default) survives restarts and works across API replicas; memory is for experiments.
Either way the serializer only revives our own state types (explicit allowlist), never
arbitrary classes named in a stored checkpoint.
"""

import asyncio
import sys
import typing
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from pydantic import BaseModel

from app.config import Settings


def reachable_types(roots: list[type]) -> set[tuple[str, str]]:
    """Our own model/enum classes reachable from the state types."""
    seen: set[type] = set()

    def walk(tp: Any) -> None:
        for arg in typing.get_args(tp):
            walk(arg)
        if not isinstance(tp, type) or tp in seen or not tp.__module__.startswith("app."):
            return
        seen.add(tp)
        if issubclass(tp, BaseModel):
            for f in tp.model_fields.values():
                walk(f.annotation)

    for r in roots:
        walk(r)
    return {(t.__module__, t.__name__) for t in seen}


class RevalidatingSerializer(JsonPlusSerializer):
    """LangGraph revives Pydantic models with `model_construct` (no validation), so nested
    models come back as plain dicts: `plan.costs.total` fails after a restart. Re-validate our
    own models on load. (The in-memory saver never deserialises, which hides the problem.)"""

    def loads_typed(self, data: tuple[str, bytes]) -> Any:
        return _revalidate(super().loads_typed(data))


def _revalidate(obj: Any) -> Any:
    if isinstance(obj, BaseModel) and type(obj).__module__.startswith("app."):
        cls = type(obj)
        return cls.model_validate({k: _revalidate(getattr(obj, k, None)) for k in cls.model_fields
                                   if k in obj.__dict__})
    if isinstance(obj, dict):
        return {k: _revalidate(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_revalidate(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_revalidate(v) for v in obj)
    return obj


def make_serde(state_types: list[type]) -> JsonPlusSerializer:
    return RevalidatingSerializer(allowed_msgpack_modules=sorted(reachable_types(state_types)))


def psycopg_url(database_url: str) -> str:
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@asynccontextmanager
async def open_checkpointer(settings: Settings, state_types: list[type],
                            database_url: str | None = None):
    serde = make_serde(state_types)
    if settings.checkpointer == "memory":
        yield InMemorySaver(serde=serde)
        return
    if sys.platform == "win32" and isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop):
        raise RuntimeError("psycopg needs a selector event loop on Windows: run with "
                           "asyncio.run(..., loop_factory=asyncio.SelectorEventLoop)")
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    pool = AsyncConnectionPool(psycopg_url(database_url or settings.database_url), open=False,
                               max_size=10, kwargs={"autocommit": True, "prepare_threshold": 0,
                                                    "row_factory": dict_row})
    await pool.open()
    try:
        saver = AsyncPostgresSaver(pool, serde=serde)
        await saver.setup()  # idempotent: creates/migrates its own tables
        yield saver
    finally:
        await pool.close()
