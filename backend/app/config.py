"""Application settings, loaded from environment variables and the repo-root .env file."""

import datetime as dt
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", REPO_ROOT / "backend" / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        env_ignore_empty=True,  # "APP_TODAY=" or an unset compose variable means "not set"
        extra="ignore",
    )

    # LLM. gpt-oss-120b with function calling was the only Groq combination that extracted
    # trip details reliably in testing (json_schema mode returned all nulls; 20b got years wrong).
    groq_api_key: SecretStr | None = None
    llm_provider: Literal["groq"] = "groq"
    llm_model: str = "openai/gpt-oss-120b"
    llm_fast_model: str = "openai/gpt-oss-20b"
    llm_temperature: float = 0.1
    llm_timeout_seconds: float = 45.0
    llm_max_retries: int = 2

    # Planner limits
    max_replans: int = 3
    # Step-by-step booking: the traveller picks the travel mode, class and journeys (asked after
    # the details are complete). False plans the whole trip in one go, as tests and evals expect.
    guided_planning: bool = True

    # Database
    database_url: str = "postgresql+asyncpg://trip:trip@localhost:5433/tripplanner"

    # Providers: "mock" is the generated dataset. Real adapters (e.g. a Cleartrip or
    # IRCTC partner API) register under their own names without touching callers.
    flight_provider: Literal["mock"] = "mock"
    train_provider: Literal["mock"] = "mock"
    bus_provider: Literal["mock"] = "mock"
    hotel_provider: Literal["mock"] = "mock"
    weather_provider: Literal["open_meteo", "climate"] = "open_meteo"

    # Conversation state: "postgres" survives restarts; "memory" is for quick experiments.
    checkpointer: Literal["postgres", "memory"] = "postgres"

    # Knowledge base. fastembed runs the model locally (ONNX, no GPU, no API key);
    # "hashing" is a dependency-free keyword embedder used in tests.
    embedding_provider: Literal["fastembed", "hashing"] = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: Path = Path.home() / ".cache" / "tripplanner" / "fastembed"
    kb_min_similarity: float = 0.55  # below this a vector hit doesn't count as an answer

    # Booking. Comma-separated fault rules for the mock suppliers, e.g.
    # BOOKING_FAULTS="price:outbound=+15%,payment=declined" (see app/booking/gateway.py).
    booking_faults: str = ""

    # Web API. demo_mode enables the fault/disruption controls (never on in production).
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    demo_mode: bool = True
    rate_limit_per_minute: int = 20   # chat messages + simulated events per client; 0 = off
    app_today: dt.date | None = None  # pin "today" for demos and reproducible runs

    # Observability (optional): Langfuse traces of every graph run and LLM call.
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"

    # Evals
    eval_record_interval: float = 14.0  # seconds between live LLM calls when recording evals

    # Synthetic data
    data_seed: int = 42

    # Outbound HTTP
    http_timeout_seconds: float = 8.0
    http_max_retries: int = 2
    open_meteo_forecast_url: str = "https://api.open-meteo.com/v1/forecast"
    open_meteo_archive_url: str = "https://archive-api.open-meteo.com/v1/archive"


@lru_cache
def get_settings() -> Settings:
    return Settings()
