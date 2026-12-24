"""Settings, read from environment variables and the repo-root .env file."""

import datetime as dt
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", REPO_ROOT / "backend" / ".env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    # LLM (Groq through LangChain). gpt-oss-120b with function calling extracts reliably.
    groq_api_key: SecretStr | None = None
    llm_model: str = "openai/gpt-oss-120b"
    llm_temperature: float = 0.1

    # PostgreSQL: app tables (SQLAlchemy) and LangGraph checkpoints live in the same database.
    database_url: str = "postgresql+asyncpg://trip:trip@localhost:5433/tripbooking"

    # Knowledge base: local fastembed model, FAISS index cached on disk.
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_cache_dir: Path = Path.home() / ".cache" / "tripplanner" / "fastembed"
    kb_index_dir: Path = Path.home() / ".cache" / "tripbooking" / "faiss"
    kb_min_score: float = 0.58  # cosine; off-topic questions score ~0.47-0.56 on this data

    # Weather: live Open-Meteo forecast; "climate" uses monthly averages only (offline).
    weather_mode: str = "live"
    open_meteo_url: str = "https://api.open-meteo.com/v1/forecast"

    # Self-correction: how many times the plan may be repaired before asking the user.
    max_corrections: int = 2

    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    app_today: dt.date | None = None  # pin "today" for demos and tests


@lru_cache
def get_settings() -> Settings:
    return Settings()
