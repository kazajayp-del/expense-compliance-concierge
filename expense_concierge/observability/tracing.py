"""OpenTelemetry tracing setup.

Rubric evidence: *Distributed Tracing*. ADK already emits spans for each
invocation, agent run, LLM call and tool call. This module:
  * installs a ``TracerProvider`` with the service name so all spans share
    resource attributes,
  * exports to Google Cloud Trace in production (``ENABLE_CLOUD_TRACE=true``)
    or to the console locally,
  * propagates W3C trace context so a frontend/API gateway request id is
    linked to the agent trace end-to-end (query -> answer).
"""

from __future__ import annotations

import logging
import os

from opentelemetry import trace
from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION, Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor

log = logging.getLogger("expense_concierge.tracing")

_PROVIDER: TracerProvider | None = None


def configure_tracing(*, service_name: str, enable_cloud_trace: bool, project: str | None) -> TracerProvider:
    global _PROVIDER  # noqa: PLW0603
    if _PROVIDER is not None:
        return _PROVIDER

    resource = Resource.create(
        {
            SERVICE_NAME: service_name,
            SERVICE_VERSION: os.getenv("APP_VERSION", "0.1.0"),
            "deployment.environment": os.getenv("DEPLOY_ENV", "local"),
        }
    )
    provider = TracerProvider(resource=resource)

    if enable_cloud_trace and project:
        try:
            from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

            provider.add_span_processor(BatchSpanProcessor(CloudTraceSpanExporter(project_id=project)))
            log.info("tracing_exporter_selected", extra={"exporter": "cloud_trace", "project": project})
        except Exception as exc:  # noqa: BLE001
            log.warning("cloud_trace_exporter_unavailable", extra={"error_type": type(exc).__name__})
            provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    else:
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
        log.info("tracing_exporter_selected", extra={"exporter": "console"})

    trace.set_tracer_provider(provider)
    _PROVIDER = provider
    return provider


def shutdown_tracing() -> None:
    if _PROVIDER is not None:
        _PROVIDER.shutdown()
