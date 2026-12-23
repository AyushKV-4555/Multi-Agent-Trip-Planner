"""Integration fixtures: a throwaway `<db>_test` database, migrated and seeded once per run.

Needs the Postgres container (`docker compose up -d`); tests are skipped if it's down.
"today" is pinned so every price and availability assertion is reproducible.
"""

import datetime as dt
from pathlib import Path

import asyncpg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url

from app.config import get_settings
from app.data.seed import seed_database
from app.db.session import make_engine, make_sessionmaker
from app.providers.mock.buses import MockBusProvider
from app.providers.mock.flights import MockFlightProvider
from app.providers.mock.hotels import MockHotelProvider
from app.providers.mock.trains import MockTrainProvider
from app.services.clock import IST, FixedClock
from app.services.places import PlaceDirectory

TODAY = dt.date(2026, 12, 22)
BACKEND = Path(__file__).resolve().parents[2]


def _test_url() -> tuple[str, str, str]:
    url = make_url(get_settings().database_url)
    test_db = f"{url.database}_test"
    admin = url.set(drivername="postgresql", database="postgres")
    return (url.set(database=test_db).render_as_string(hide_password=False),
            admin.render_as_string(hide_password=False), test_db)


@pytest.fixture(scope="session")
async def engine():
    test_url, admin_url, test_db = _test_url()
    try:
        admin = await asyncpg.connect(admin_url, timeout=3)
    except (OSError, asyncpg.PostgresError) as e:
        pytest.skip(f"Postgres not reachable ({e}); run `docker compose up -d`")
    await admin.execute(f'DROP DATABASE IF EXISTS "{test_db}" WITH (FORCE)')
    await admin.execute(f'CREATE DATABASE "{test_db}"')
    await admin.close()

    eng = make_engine(test_url)
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.attributes["configure_logger"] = False

    def upgrade(sync_conn) -> None:
        cfg.attributes["connection"] = sync_conn
        command.upgrade(cfg, "head")

    async with eng.begin() as conn:
        await conn.run_sync(upgrade)
    await seed_database(eng, seed=42)
    yield eng
    await eng.dispose()


@pytest.fixture(scope="session")
def sessions(engine):
    return make_sessionmaker(engine)


@pytest.fixture(scope="session")
def clock() -> FixedClock:
    return FixedClock(dt.datetime.combine(TODAY, dt.time(9, 0), tzinfo=IST))


@pytest.fixture(scope="session")
async def places(sessions) -> PlaceDirectory:
    return await PlaceDirectory.load(sessions)


@pytest.fixture(scope="session")
def flights(sessions, places, clock) -> MockFlightProvider:
    return MockFlightProvider(sessions, places, clock)


@pytest.fixture(scope="session")
def trains(sessions, places, clock) -> MockTrainProvider:
    return MockTrainProvider(sessions, places, clock)


@pytest.fixture(scope="session")
def buses(sessions, places, clock) -> MockBusProvider:
    return MockBusProvider(sessions, places, clock)


@pytest.fixture(scope="session")
def hotels(sessions, places, clock) -> MockHotelProvider:
    return MockHotelProvider(sessions, places, clock)


# ------------------------------------------------------------------ planner


@pytest.fixture(scope="session")
async def kb_indexed(sessions):
    """A small knowledge base (a few cities + India-wide pages) with the hashing embedder:
    real chunking, SQL and fusion; deterministic, instant, no model download."""
    from app.knowledge.embeddings import HashingEmbedder
    from app.knowledge.index import index_guides
    n = await index_guides(sessions, HashingEmbedder(), force=True,
                           city_ids={"goa", "gangtok", "leh", "jaipur", "agra", "manali"})
    assert n > 100
    return n


@pytest.fixture(scope="session")
async def base_ctx(sessions, clock, kb_indexed):
    import httpx

    from app.config import get_settings
    from app.graph.context import build_context
    from app.knowledge.embeddings import HashingEmbedder
    from app.llm.fake import ScriptedLLM

    settings = get_settings().model_copy(update={"weather_provider": "climate",
                                                 "guided_planning": False})
    async with httpx.AsyncClient() as http:
        ctx = await build_context(settings, sessions, clock, http, llm=ScriptedLLM(),
                                  embedder=HashingEmbedder(), narrate=False)
    ctx.tips = False  # tips need their own scripted responses; tested separately
    return ctx
