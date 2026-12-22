"""Everything the planner graph needs, built once per process and shared by all threads."""

from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.intake import IntakeAgent
from app.agents.presenter import Presenter
from app.agents.replanner import Replanner
from app.agents.stay import StayAgent
from app.agents.transport import TransportAgent
from app.config import Settings
from app.llm.base import LLM
from app.providers.registry import Providers, build_providers
from app.services.attractions import AttractionCatalog
from app.services.clock import Clock


@dataclass
class PlannerContext:
    settings: Settings
    providers: Providers
    attractions: AttractionCatalog
    llm: LLM
    clock: Clock
    intake: IntakeAgent
    transport: TransportAgent
    stay: StayAgent
    replanner: Replanner
    presenter: Presenter
    narrate: bool = True   # LLM summary on top of the deterministic plan


def make_llm(settings: Settings) -> LLM:
    if settings.llm_provider == "groq":
        from app.llm.groq import GroqLLM
        return GroqLLM(settings)
    raise ValueError(f"unknown LLM provider {settings.llm_provider!r}")


async def build_context(settings: Settings, sessions: async_sessionmaker[AsyncSession],
                        clock: Clock, http: httpx.AsyncClient, llm: LLM | None = None,
                        narrate: bool = True) -> PlannerContext:
    providers = await build_providers(settings, sessions, clock, http)
    attractions = await AttractionCatalog.load(sessions)
    llm = llm or make_llm(settings)
    transport = TransportAgent(providers)
    return PlannerContext(
        settings=settings, providers=providers, attractions=attractions, llm=llm, clock=clock,
        intake=IntakeAgent(llm, providers.places), transport=transport,
        stay=StayAgent(providers), replanner=Replanner(llm, transport, clock),
        presenter=Presenter(llm, providers.places), narrate=narrate)
