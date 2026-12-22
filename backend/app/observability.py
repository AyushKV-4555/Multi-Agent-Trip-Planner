"""Optional tracing to Langfuse: every graph run becomes a trace (nodes, LLM calls with prompts,
tokens and latency), grouped by conversation (session = thread id) and user.

Off unless LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set and the SDK is installed
(`pip install -e ".[observability]"`). Tracing must never break planning, so any setup problem
is logged once and tracing stays off. Prompts are traced after the input guardrails, so
redacted personal data never reaches the tracing backend either.
"""

import logging
from typing import Any

from app.config import Settings

log = logging.getLogger(__name__)


def langchain_callbacks(settings: Settings) -> list[Any]:
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return []
    public, secret = settings.langfuse_public_key, settings.langfuse_secret_key.get_secret_value()
    try:
        try:  # Langfuse SDK v3: configure the client, the handler uses it
            from langfuse import Langfuse
            from langfuse.langchain import CallbackHandler
            Langfuse(public_key=public, secret_key=secret, host=settings.langfuse_host)
            handler = CallbackHandler()
        except ImportError:  # SDK v2
            from langfuse.callback import CallbackHandler
            handler = CallbackHandler(public_key=public, secret_key=secret, host=settings.langfuse_host)
    except Exception as e:  # not installed, bad config: plan without tracing
        log.warning("Langfuse tracing disabled: %s", e)
        return []
    log.info("Langfuse tracing on (%s)", settings.langfuse_host)
    return [handler]


def trace_metadata(thread_id: str, user_id: str | None) -> dict[str, Any]:
    """Langfuse reads these keys from the run metadata to group traces."""
    meta: dict[str, Any] = {"langfuse_session_id": thread_id}
    if user_id:
        meta["langfuse_user_id"] = user_id
    return meta
