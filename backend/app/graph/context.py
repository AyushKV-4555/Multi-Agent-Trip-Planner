"""Everything the planner graph needs, built once per process and shared by all threads."""

from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.advisor import Advisor
from app.agents.intake import IntakeAgent
from app.agents.presenter import Presenter
from app.agents.replanner import Replanner
from app.agents.stay import StayAgent
from app.agents.transport import TransportAgent
from app.booking.disruptions import DisruptionHandler
from app.booking.gateway import FaultInjector, MockPaymentGateway, MockSupplierGateway
from app.booking.repository import BookingRepository
from app.booking.service import BookingService
from app.config import Settings
from app.db.repositories import ProfileRepository, TripRepository
from app.knowledge.embeddings import Embedder, make_embedder
from app.knowledge.retriever import KnowledgeBase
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
    advisor: Advisor
    kb: KnowledgeBase
    trips: TripRepository
    profiles: ProfileRepository
    booking: BookingService
    disruptions: DisruptionHandler
    faults: FaultInjector
    narrate: bool = True   # LLM summary on top of the deterministic plan
    tips: bool = True      # grounded local tips from the knowledge base

    def with_llm(self, llm: LLM) -> "PlannerContext":
        """Same providers and data, different model (tests, or a per-request model choice)."""
        from dataclasses import replace
        return replace(self, llm=llm, intake=IntakeAgent(llm, self.providers.places),
                       replanner=Replanner(llm, self.transport, self.clock),
                       presenter=Presenter(llm, self.providers.places),
                       advisor=Advisor(llm, self.kb))


def make_llm(settings: Settings) -> LLM:
    if settings.llm_provider == "groq":
        from app.llm.groq import GroqLLM
        return GroqLLM(settings)
    raise ValueError(f"unknown LLM provider {settings.llm_provider!r}")


async def build_context(settings: Settings, sessions: async_sessionmaker[AsyncSession],
                        clock: Clock, http: httpx.AsyncClient, llm: LLM | None = None,
                        embedder: Embedder | None = None, narrate: bool = True) -> PlannerContext:
    providers = await build_providers(settings, sessions, clock, http)
    attractions = await AttractionCatalog.load(sessions)
    llm = llm or make_llm(settings)
    embedder = embedder or make_embedder(settings)
    kb = KnowledgeBase(sessions, embedder, settings.kb_min_similarity)
    transport = TransportAgent(providers)
    stay = StayAgent(providers)
    faults = FaultInjector.parse([f for f in settings.booking_faults.split(",") if f.strip()])
    booking = BookingService(MockSupplierGateway(providers, faults),
                             MockPaymentGateway(sessions, faults), BookingRepository(sessions), clock)
    return PlannerContext(
        settings=settings, providers=providers, attractions=attractions, llm=llm, clock=clock,
        intake=IntakeAgent(llm, providers.places), transport=transport,
        stay=stay, replanner=Replanner(llm, transport, clock),
        presenter=Presenter(llm, providers.places), advisor=Advisor(llm, kb), kb=kb,
        trips=TripRepository(sessions), profiles=ProfileRepository(sessions),
        booking=booking, disruptions=DisruptionHandler(transport, stay), faults=faults,
        narrate=narrate)
