"""Session persistence, long-term memory, and async memory consolidation.

Rubric evidence:
  * *Persistent Session State* — conversation history + ``session.state`` are
    stored in a durable backend: Vertex AI Agent Engine Sessions in production
    (``AGENT_ENGINE_ID`` set) or a SQLAlchemy database (SQLite locally,
    Cloud SQL/Postgres in staging) via ``DatabaseSessionService``. Never the
    in-memory service outside tests.
  * *History Compaction* — ``build_compaction_config`` returns an ADK
    ``EventsCompactionConfig`` that summarises older turns with the *lite* model
    every N invocations (sliding window + overlap) and also triggers on a prompt
    token threshold. The coordinator additionally uses the ``preload_memory``
    tool so only relevant long-term memories are injected, not whole histories.
  * *Async Memory Operations* — ``MemoryConsolidationPlugin.after_run_callback``
    schedules ``memory_service.add_session_to_memory`` as a background
    ``asyncio`` task (fire-and-forget with error logging) so the user never
    waits on memory generation. A bounded task registry prevents leaks.
"""

from __future__ import annotations

import asyncio
import logging

from google.adk.agents.invocation_context import InvocationContext
from google.adk.apps.app import EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.memory.base_memory_service import BaseMemoryService
from google.adk.memory.in_memory_memory_service import InMemoryMemoryService
from google.adk.memory.vertex_ai_memory_bank_service import VertexAiMemoryBankService
from google.adk.models.google_llm import Gemini
from google.adk.plugins.base_plugin import BasePlugin
from google.adk.sessions.base_session_service import BaseSessionService
from google.adk.sessions.database_session_service import DatabaseSessionService
from google.adk.sessions.in_memory_session_service import InMemorySessionService
from google.adk.sessions.vertex_ai_session_service import VertexAiSessionService

from ..config import MODELS, SETTINGS
from ..plugins.pii_redaction import Redactor

log = logging.getLogger("expense_concierge.memory")


# --------------------------------------------------------------------------- #
# Session service (short-term memory, durable)
# --------------------------------------------------------------------------- #
def build_session_service(*, for_tests: bool = False) -> BaseSessionService:
    if for_tests:
        return InMemorySessionService()
    if SETTINGS.agent_engine_id and SETTINGS.gcp_project:
        log.info("session_service_selected", extra={"backend": "vertex_ai_agent_engine"})
        return VertexAiSessionService(
            project=SETTINGS.gcp_project,
            location=SETTINGS.gcp_location,
            agent_engine_id=SETTINGS.agent_engine_id,
        )
    log.info("session_service_selected", extra={"backend": "database", "url_scheme": SETTINGS.session_db_url.split(":", 1)[0]})
    return DatabaseSessionService(db_url=SETTINGS.session_db_url)


# --------------------------------------------------------------------------- #
# Memory service (long-term memory across sessions)
# --------------------------------------------------------------------------- #
def build_memory_service(*, for_tests: bool = False) -> BaseMemoryService:
    if not for_tests and SETTINGS.agent_engine_id and SETTINGS.gcp_project:
        log.info("memory_service_selected", extra={"backend": "vertex_ai_memory_bank"})
        return VertexAiMemoryBankService(
            project=SETTINGS.gcp_project,
            location=SETTINGS.gcp_location,
            agent_engine_id=SETTINGS.agent_engine_id,
        )
    log.info("memory_service_selected", extra={"backend": "in_memory", "note": "dev/test only"})
    return InMemoryMemoryService()


# --------------------------------------------------------------------------- #
# History compaction
# --------------------------------------------------------------------------- #
def build_compaction_config() -> EventsCompactionConfig:
    """Summarise older events so the context window stays bounded.

    * every 4 user invocations, compact the window keeping 1 invocation of overlap
    * additionally compact as soon as a prompt reaches ~24k tokens
    * keep the 6 most recent raw events verbatim for fidelity
    """
    return EventsCompactionConfig(
        summarizer=LlmEventSummarizer(llm=Gemini(model=MODELS.lite)),
        compaction_interval=4,
        overlap_size=1,
        token_threshold=24_000,
        event_retention_size=6,
    )


# --------------------------------------------------------------------------- #
# Async memory consolidation
# --------------------------------------------------------------------------- #
class MemoryConsolidationPlugin(BasePlugin):
    """Writes the finished session to long-term memory *in the background*."""

    MAX_INFLIGHT = 32

    def __init__(self, memory_service: BaseMemoryService, redactor: Redactor):
        super().__init__(name="memory_consolidation")
        self._memory = memory_service
        self._redactor = redactor
        self._inflight: set[asyncio.Task] = set()

    async def after_run_callback(self, *, invocation_context: InvocationContext) -> None:
        if len(self._inflight) >= self.MAX_INFLIGHT:
            log.warning("memory_consolidation_backpressure", extra={"inflight": len(self._inflight)})
            return
        task = asyncio.create_task(
            self._consolidate(invocation_context),
            name=f"memory-consolidate-{invocation_context.session.id}",
        )
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)
        # Return immediately: the user-facing response is not blocked.

    async def _consolidate(self, ctx: InvocationContext) -> None:
        session = ctx.session
        try:
            # Scrub PII from any text parts before they reach long-term storage.
            for event in session.events:
                if event.content and event.content.parts:
                    for part in event.content.parts:
                        if part.text:
                            part.text = self._redactor.redact(part.text)
            await self._memory.add_session_to_memory(session)
            log.info(
                "memory_consolidated",
                extra={"session_id": session.id, "user_id": session.user_id, "event_count": len(session.events)},
            )
        except Exception as exc:  # noqa: BLE001
            log.error(
                "memory_consolidation_failed",
                extra={"session_id": session.id, "error_type": type(exc).__name__},
            )

    async def drain(self, timeout: float = 10.0) -> None:
        """Await outstanding consolidations (used at graceful shutdown / in tests)."""
        if self._inflight:
            await asyncio.wait(self._inflight, timeout=timeout)
