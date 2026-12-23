"""Shared eval plumbing: a pinned world, the LLM in offline/replay/record mode, and reports.

The world is pinned so a run is reproducible anywhere: the seeded dataset (seed 42), "today"
fixed at 2026-12-22 09:00 IST, climate-normal weather (no network). With the same dataset
fingerprint, the same prompts are produced, so recorded model answers replay exactly.
"""

import dataclasses
import datetime as dt
import json
import logging
import statistics
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import text

from app.config import Settings, get_settings
from app.db.session import make_engine, make_sessionmaker
from app.graph.checkpoint import make_serde
from app.graph.context import PlannerContext, build_context, make_llm
from app.graph.planner import STATE_TYPES, TripPlanner
from app.llm.base import LLM
from app.llm.cache import CachingLLM
from app.services.clock import IST, FixedClock

log = logging.getLogger(__name__)

TODAY = dt.date(2026, 12, 22)
EVALS_DIR = Path(__file__).resolve().parent
CASES = EVALS_DIR / "cases"
RECORDINGS = EVALS_DIR / "recordings"
DATASET_FINGERPRINT = "d3d0a1b2dbf80275"  # seed 42, generator v2: what the recordings were made on


@dataclass
class World:
    settings: Settings
    ctx: PlannerContext
    sessions: Any
    fingerprint: str | None

    def planner(self, llm: LLM | None = None) -> TripPlanner:
        ctx = self.ctx.with_llm(llm) if llm is not None else self.ctx
        return TripPlanner(ctx, InMemorySaver(serde=make_serde(STATE_TYPES)))


@asynccontextmanager
async def world(llm: LLM | None = None, embedder=None):
    """Planner context on the configured database, with the clock pinned to TODAY."""
    settings = get_settings().model_copy(update={"weather_provider": "climate",
                                                 "guided_planning": False})
    engine = make_engine(settings.database_url)
    sessions = make_sessionmaker(engine)
    clock = FixedClock(dt.datetime.combine(TODAY, dt.time(9, 0), tzinfo=IST))
    try:
        async with engine.connect() as conn:
            fp = (await conn.execute(text(
                "select value from dataset_meta where key = 'fingerprint'"))).scalar()
        if fp != DATASET_FINGERPRINT:
            log.warning("dataset fingerprint %s != %s the recordings were made on: expect replay "
                        "misses (seed with `python -m app.cli seed`)", fp, DATASET_FINGERPRINT)
        async with httpx.AsyncClient() as http:
            from app.llm.fake import ScriptedLLM
            ctx = await build_context(settings, sessions, clock, http, llm=llm or ScriptedLLM(),
                                      embedder=embedder, narrate=False)
            ctx.tips = False
            yield World(settings, ctx, sessions, fp)
    finally:
        await engine.dispose()


def recorded_llm(suite: str, mode: str, settings: Settings | None = None) -> CachingLLM:
    """mode: replay (recordings only, no network) or record (call Groq on a miss)."""
    settings = settings or get_settings()
    inner = make_llm(settings) if mode == "record" else None
    return CachingLLM(inner, RECORDINGS / f"{suite}.jsonl",
                      model_tag=f"{settings.llm_model}|{settings.llm_fast_model}",
                      replay_only=mode != "record", min_interval=settings.eval_record_interval)


class SnapshotKB:
    """Knowledge-base retrieval, recorded alongside the model answers.

    pgvector's HNSW index is approximate and built randomly, so two machines that index the same
    guides can order near-ties differently, which changes the prompt and misses the recording.
    Record mode passes searches through to the live index and saves the results; replay mode
    serves them back, so the model sees byte-identical passages anywhere. (Retrieval quality
    itself is measured live, with a tolerant metric, in the advisor eval.)
    """

    def __init__(self, live, path: Path, mode: str) -> None:
        self._live = live
        self._path = path
        self._record = mode == "record"
        self.min_similarity = live.min_similarity
        self._snap: dict[str, list[dict]] = (json.loads(path.read_text(encoding="utf-8"))
                                             if path.exists() else {})

    @staticmethod
    def _key(query: str, city_ids, k: int, include_general: bool) -> str:
        return json.dumps([query, sorted(city_ids or []), k, include_general], ensure_ascii=False)

    async def search(self, query: str, city_ids=None, k: int = 5, include_general: bool = True):
        from app.knowledge.retriever import Passage
        key = self._key(query, city_ids, k, include_general)
        if self._record:
            found = await self._live.search(query, city_ids, k=k, include_general=include_general)
            self._snap[key] = [dataclasses.asdict(p) for p in found]
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(self._snap, indent=1, ensure_ascii=False), encoding="utf-8")
            return found
        if key not in self._snap:
            raise LookupError(f"no retrieval snapshot for {query!r}: re-record this eval")
        return [Passage(**d) for d in self._snap[key]]

    def relevant(self, p) -> bool:
        return p.keyword_hit or (p.similarity is not None and p.similarity >= self.min_similarity)


def load_cases(name: str) -> list[dict]:
    return json.loads((CASES / f"{name}.json").read_text(encoding="utf-8"))


# --------------------------------------------------------------------- reporting


@dataclass
class Metric:
    name: str
    value: float
    threshold: float | None = None   # value must be >= threshold
    fmt: str = "pct"

    @property
    def ok(self) -> bool:
        return self.threshold is None or self.value >= self.threshold - 1e-9

    def shown(self, v: float | None = None) -> str:
        v = self.value if v is None else v
        return f"{v:.0%}" if self.fmt == "pct" else (f"{v:,.0f} ms" if self.fmt == "ms" else f"{v:,.1f}")


@dataclass
class Report:
    suite: str
    mode: str
    metrics: list[Metric] = field(default_factory=list)
    cases: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return all(m.ok for m in self.metrics)

    def add(self, name: str, value: float, threshold: float | None = None, fmt: str = "pct") -> None:
        self.metrics.append(Metric(name, value, threshold, fmt))

    def markdown(self) -> str:
        lines = [f"## {self.suite} ({self.mode}) — {'PASS' if self.ok else 'FAIL'}", "",
                 "| metric | value | gate |", "|---|---|---|"]
        for m in self.metrics:
            gate = "" if m.threshold is None else f"≥ {m.shown(m.threshold)} {'✅' if m.ok else '❌'}"
            lines.append(f"| {m.name} | {m.shown()} | {gate} |")
        if self.usage:
            lines += ["", "LLM: " + ", ".join(f"{k} {v}" for k, v in self.usage.items())]
        failed = [c for c in self.cases if not c.get("ok", True)]
        if failed:
            lines += ["", f"Failing cases ({len(failed)}):", ""]
            lines += [f"- `{c['id']}`: {'; '.join(c.get('problems', []))}" for c in failed[:25]]
        lines += [f"- {n}" for n in self.notes]
        return "\n".join(lines) + "\n"

    def to_json(self) -> dict:
        return {"suite": self.suite, "mode": self.mode, "ok": self.ok, "usage": self.usage,
                "metrics": [{"name": m.name, "value": m.value, "threshold": m.threshold, "ok": m.ok}
                            for m in self.metrics], "cases": self.cases, "notes": self.notes}


def rate(flags: list[bool]) -> float:
    return sum(flags) / len(flags) if flags else 1.0


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[int(p) - 1]
