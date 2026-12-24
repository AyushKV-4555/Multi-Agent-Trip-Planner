"""Shared fixtures.

- The LLM is a scripted fake (no API calls, no quota): structured outputs are queued per schema,
  plain-text answers in order, and every prompt the model saw is recorded for assertions.
- Embeddings are a keyword-hashing stand-in for the fastembed model, so the FAISS index builds in
  seconds and retrieval is deterministic.
- Database tests use a throwaway `<db>_test` database (needs `docker compose up -d postgres`).
"""

import asyncio
import datetime as dt
import hashlib
import json
import math
import re
import sys
from collections import defaultdict, deque
from pathlib import Path

import asyncpg
import httpx
import pytest
from alembic import command
from alembic.config import Config
from langchain_community.vectorstores import FAISS
from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage
from langchain_core.runnables import Runnable, RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.engine import make_url

from app.api import Services
from app.config import Settings, get_settings
from app.database import make_engine, make_sessions
from app.graph.state import Deps
from app.graph.workflow import build_graph
from app.knowledge import KnowledgeBase, build_documents
from app.main import create_app

TODAY = dt.date(2027, 1, 10)
BACKEND = Path(__file__).resolve().parents[1]


def pytest_asyncio_loop_factories(config, item):
    # psycopg's async driver (LangGraph's Postgres checkpointer) needs a selector loop on Windows.
    return {"selector" if sys.platform == "win32" else "default":
            asyncio.SelectorEventLoop if sys.platform == "win32" else asyncio.new_event_loop}


class FakeModel(Runnable):
    """Stands in for ChatGroq. Queue outputs with `.add(SchemaName, {...})` / `.say("text")`."""

    def __init__(self) -> None:
        self.queues: dict[str, deque] = defaultdict(deque)
        self.texts: deque[str] = deque()
        self.prompts: list[tuple[str, str]] = []  # (schema name or "text", rendered prompt)

    def add(self, schema: str, value) -> "FakeModel":
        self.queues[schema].append(value)
        return self

    def say(self, text: str) -> "FakeModel":
        self.texts.append(text)
        return self

    def with_structured_output(self, schema, **_):
        def run(prompt):
            self.prompts.append((schema.__name__, prompt.to_string()))
            value = self.queues[schema.__name__].popleft()  # IndexError = test forgot to script it
            if callable(value):
                value = value(prompt.to_string())
            return value if isinstance(value, schema) else schema(**value)

        return RunnableLambda(run)

    def invoke(self, prompt, config=None, **_):
        self.prompts.append(("text", prompt.to_string()))
        return AIMessage(self.texts.popleft())

    def calls(self, kind: str) -> list[str]:
        return [p for k, p in self.prompts if k == kind]


class HashingEmbeddings(Embeddings):
    """Bag-of-words hashed into 512 dimensions: crude, but deterministic and fast."""

    STOP = {"the", "a", "an", "and", "or", "of", "to", "in", "is", "are", "for", "on", "at", "it", "i",
            "what", "how", "do", "can", "should", "you", "there", "be", "with", "my", "me"}

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * 512
        for word in re.findall(r"[a-z]+", text.lower()):
            if word not in self.STOP and len(word) > 2:
                v[int(hashlib.md5(word[:6].encode()).hexdigest(), 16) % 512] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


@pytest.fixture(scope="session")
def kb() -> KnowledgeBase:
    store = FAISS.from_documents(build_documents(), HashingEmbeddings(), normalize_L2=True)
    return KnowledgeBase(store, min_score=0.25)


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(weather_mode="climate", app_today=TODAY, groq_api_key=None)


# ---- database ------------------------------------------------------------------------------

def _test_urls() -> tuple[str, str, str]:
    url = make_url(get_settings().database_url)
    name = f"{url.database}_test"
    admin = url.set(drivername="postgresql", database="postgres").render_as_string(hide_password=False)
    return url.set(database=name).render_as_string(hide_password=False), admin, name


@pytest.fixture(scope="session")
async def db_url() -> str:
    test_url, admin_url, name = _test_urls()
    try:
        admin = await asyncpg.connect(admin_url, timeout=3)
    except (OSError, asyncpg.PostgresError) as e:
        pytest.skip(f"Postgres not reachable ({e}); run `docker compose up -d postgres`")
    await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    await admin.execute(f'CREATE DATABASE "{name}"')
    await admin.close()
    engine = make_engine(test_url)
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.attributes["configure_logger"] = False

    def upgrade(sync_conn) -> None:
        cfg.attributes["connection"] = sync_conn
        command.upgrade(cfg, "head")

    async with engine.begin() as conn:
        await conn.run_sync(upgrade)
    await engine.dispose()
    return test_url


@pytest.fixture(scope="session")
async def sessions(db_url):
    engine = make_engine(db_url)
    yield make_sessions(engine)
    await engine.dispose()


# ---- app -----------------------------------------------------------------------------------

@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
def services(model, kb, sessions, settings) -> Services:
    deps = Deps(settings=settings, model=model, kb=kb, sessions=sessions, today=lambda: TODAY)
    return Services(graph=build_graph(InMemorySaver()), deps=deps)


class Client:
    """Talks to the API like the browser does, and parses the event stream."""

    def __init__(self, http: httpx.AsyncClient, user_id: str) -> None:
        self.http = http
        self.user_id = user_id
        self.thread_id: str | None = None
        self.progress: list[str] = []

    async def send(self, **body) -> dict:
        payload = {"user_id": self.user_id, "thread_id": self.thread_id, **body}
        resp = await self.http.post("/api/chat", json=payload)
        assert resp.status_code == 200, resp.text
        state = None
        for block in resp.text.strip().split("\n\n"):
            event, data = block.split("\n", 1)
            data = json.loads(data.removeprefix("data: "))
            match event.removeprefix("event: "):
                case "thread":
                    self.thread_id = data["thread_id"]
                case "progress":
                    self.progress.append(data["node"])
                case "error":
                    raise AssertionError(data["message"])
                case "state":
                    state = data
        return state

    async def form(self, **form) -> dict:
        return await self.send(form=form)

    async def text(self, text: str) -> dict:
        return await self.send(text=text)

    async def choose(self, **choice) -> dict:
        return await self.send(choice=choice)


@pytest.fixture
async def client(services, settings, request):
    app = create_app(services=services, settings=settings)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield Client(http, user_id=f"u-{request.node.name[:40]}".replace("[", "-").replace("]", ""))


# Trip used across tests: Mumbai -> Goa, 4 nights in February, 2 people.
TRIP = {"origin": "mumbai", "destination": "goa", "start_date": "2027-02-10", "end_date": "2027-02-14",
        "travellers": 2}


def itinerary_for(start: str, days: int, sight: str = "Basilica of Bom Jesus") -> dict:
    first = dt.date.fromisoformat(start)
    return {"days": [{"day": i + 1, "date": (first + dt.timedelta(days=i)).isoformat(), "title": f"Day {i + 1}",
                      "activities": [{"time": "10:00", "title": sight if i == 1 else f"Beach walk {i + 1}",
                                      "details": "Enjoy."}],
                      "meals": ["Goan thali"], "tip": "Carry water."} for i in range(days)],
            "tips": ["Rent a scooter."]}
