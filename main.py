"""Process entry point: wires logging, tracing, memory, plugins and the ADK App.

Run locally:
    python main.py "Is a 90 USD dinner in New York reimbursable?"
or use the ADK dev UI from the repo root:
    adk web .
"""

from __future__ import annotations

import asyncio
import logging
import sys
import uuid

from google.adk.apps.app import App
from google.adk.runners import Runner
from google.genai import types

from expense_concierge.agent import root_agent
from expense_concierge.config import MODELS, SETTINGS, get_secret
from expense_concierge.memory.services import (
    MemoryConsolidationPlugin,
    build_compaction_config,
    build_memory_service,
    build_session_service,
)
from expense_concierge.observability.logging_config import configure_logging
from expense_concierge.observability.tracing import configure_tracing, shutdown_tracing
from expense_concierge.plugins.guardrail_plugin import GuardrailPlugin
from expense_concierge.plugins.observability_plugin import ObservabilityPlugin
from expense_concierge.plugins.pii_redaction import build_redactor

log = logging.getLogger("expense_concierge.main")


def build_app(*, for_tests: bool = False) -> tuple[App, Runner, MemoryConsolidationPlugin]:
    """Construct the App + Runner with every production plugin attached."""
    redactor = build_redactor(SETTINGS.use_cloud_dlp, SETTINGS.gcp_project)
    memory_service = build_memory_service(for_tests=for_tests)
    session_service = build_session_service(for_tests=for_tests)
    consolidation = MemoryConsolidationPlugin(memory_service, redactor)

    app = App(
        name=SETTINGS.app_name,
        root_agent=root_agent,
        plugins=[
            GuardrailPlugin(judge_model=None if for_tests else MODELS.lite),
            ObservabilityPlugin(redactor),
            consolidation,
        ],
        events_compaction_config=build_compaction_config(),
    )
    runner = Runner(app=app, session_service=session_service, memory_service=memory_service)
    return app, runner, consolidation


async def chat_once(runner: Runner, user_id: str, session_id: str, text: str) -> str:
    """Send one message and return the final text response."""
    session = await runner.session_service.get_session(
        app_name=runner.app_name, user_id=user_id, session_id=session_id
    )
    if session is None:
        await runner.session_service.create_session(
            app_name=runner.app_name, user_id=user_id, session_id=session_id
        )
    final = ""
    async for event in runner.run_async(
        user_id=user_id,
        session_id=session_id,
        new_message=types.Content(role="user", parts=[types.Part(text=text)]),
    ):
        if event.is_final_response() and event.content and event.content.parts:
            final = "".join(p.text or "" for p in event.content.parts)
    return final


async def _main(argv: list[str]) -> int:
    configure_logging()
    configure_tracing(
        service_name=SETTINGS.app_name,
        enable_cloud_trace=SETTINGS.enable_cloud_trace,
        project=SETTINGS.gcp_project,
    )
    # Fail fast if the model credential is missing. Resolved from Secret
    # Manager in prod or GOOGLE_API_KEY locally; the value is never logged.
    get_secret("GOOGLE_API_KEY", required=not SETTINGS.gcp_project)

    _, runner, consolidation = build_app()
    user_id = "EMP-00042"
    session_id = uuid.uuid4().hex
    prompt = " ".join(argv) or "Is a 90 USD dinner in New York reimbursable?"
    try:
        answer = await chat_once(runner, user_id, session_id, prompt)
        print(answer)
    finally:
        await consolidation.drain()
        await runner.close()
        shutdown_tracing()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1:])))
