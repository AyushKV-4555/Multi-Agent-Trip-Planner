"""FastAPI app and entry point: `python -m app.main` (http://127.0.0.1:8000)."""

import asyncio
import datetime as dt
import logging
import sys
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api import Services, build_router
from app.config import Settings, get_settings
from app.database import make_engine, make_sessions, psycopg_url
from app.graph.state import Deps
from app.graph.workflow import build_graph, postgres_checkpointer
from app.knowledge import FastEmbed, KnowledgeBase
from app.services.llm import make_model

log = logging.getLogger(__name__)
FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"


def load_knowledge(settings: Settings) -> KnowledgeBase | None:
    try:
        embeddings = FastEmbed(settings.embedding_model, settings.embedding_cache_dir)
        return KnowledgeBase.load_or_build(embeddings, settings.kb_index_dir, settings.embedding_model,
                                           settings.kb_min_score)
    except Exception:  # the planner still works; questions say the guides are unavailable
        log.exception("Knowledge base unavailable")
        return None


async def start_services(stack: AsyncExitStack, settings: Settings) -> Services:
    engine = make_engine(settings.database_url)
    stack.push_async_callback(engine.dispose)
    saver = await stack.enter_async_context(postgres_checkpointer(psycopg_url(settings.database_url)))
    kb = await asyncio.to_thread(load_knowledge, settings)
    deps = Deps(settings=settings, model=make_model(settings), kb=kb, sessions=make_sessions(engine),
                today=lambda: settings.app_today or dt.date.today())
    if deps.model is None:
        log.warning("GROQ_API_KEY not set: forms and cards work, free text and itineraries fall back.")
    return Services(graph=build_graph(saver), deps=deps)


def create_app(services: Services | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            app.state.services = services or await start_services(stack, settings)
            yield

    app = FastAPI(title="Trip Planner", version="1.0.0", lifespan=lifespan)
    app.state.services = services  # injected (tests); otherwise set when the app starts
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"],
                       allow_headers=["*"])
    app.include_router(build_router(lambda request: request.app.state.services))
    if FRONTEND_DIST.is_dir():  # the built UI, served from the same origin
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="ui")
    return app


def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    config = uvicorn.Config(create_app(settings=settings), host=settings.api_host, port=settings.api_port)
    # psycopg (the Postgres checkpointer) can't run on Windows' default Proactor event loop.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    asyncio.run(uvicorn.Server(config).serve(), loop_factory=loop_factory)


if __name__ == "__main__":
    main()

