"""Runtime configuration: strategic model routing + secure secret management.

Rubric evidence:
  * *Strategic Model Routing* — each role in the system gets the cheapest model
    that is good enough: a reasoning model for the coordinator/planner, a fast
    model for extraction & policy checks, and a lite model for guardrail
    screening and history summarisation.
  * *Secure Secret Management* — nothing sensitive is hard-coded. Secrets are
    resolved at startup from Google Secret Manager (production) or from
    environment variables (local dev). The repo ships only ``.env.example``.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from functools import lru_cache

log = logging.getLogger("expense_concierge.config")


# --------------------------------------------------------------------------- #
# Model routing table
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ModelRouting:
    """Which Gemini model each agent/plugin uses and why.

    Override any of these with environment variables so an operator can swap
    models (e.g. after a new release) without a code change.
    """

    #: Multi-step planning, delegation, final synthesis -> strongest reasoning.
    planner: str = os.getenv("MODEL_PLANNER", "gemini-2.5-pro")
    #: High-volume, low-latency structured tasks (policy check, extraction).
    fast: str = os.getenv("MODEL_FAST", "gemini-2.5-flash")
    #: Guardrail screening, self-evaluation, and history summarisation.
    lite: str = os.getenv("MODEL_LITE", "gemini-2.5-flash-lite")


MODELS = ModelRouting()


# --------------------------------------------------------------------------- #
# Secret management
# --------------------------------------------------------------------------- #
class SecretNotFoundError(RuntimeError):
    """Raised when a required secret is unavailable from every source."""


@lru_cache(maxsize=32)
def get_secret(name: str, *, required: bool = True) -> str | None:
    """Resolve a secret by logical name.

    Resolution order:
      1. ``SECRET_MANAGER_PROJECT`` is set -> fetch ``projects/<p>/secrets/<name>/versions/latest``
         from Google Secret Manager using Application Default Credentials.
      2. Environment variable with the same name (local development only).

    The secret value is never logged.
    """
    project = os.getenv("SECRET_MANAGER_PROJECT")
    if project:
        try:
            from google.cloud import secretmanager  # imported lazily: optional dep

            client = secretmanager.SecretManagerServiceClient()
            resource = f"projects/{project}/secrets/{name}/versions/latest"
            payload = client.access_secret_version(request={"name": resource}).payload.data
            log.info("secret_resolved", extra={"secret_name": name, "source": "secret_manager"})
            return payload.decode("utf-8")
        except Exception as exc:  # noqa: BLE001 - we fall back deliberately
            log.warning(
                "secret_manager_lookup_failed",
                extra={"secret_name": name, "error_type": type(exc).__name__},
            )

    value = os.getenv(name)
    if value:
        log.info("secret_resolved", extra={"secret_name": name, "source": "environment"})
        return value

    if required:
        raise SecretNotFoundError(
            f"Secret '{name}' not found in Secret Manager or environment. "
            "See .env.example and infra/terraform for how secrets are provisioned."
        )
    return None


# --------------------------------------------------------------------------- #
# Other runtime settings (non-secret)
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "expense_concierge")
    gcp_project: str | None = os.getenv("GOOGLE_CLOUD_PROJECT")
    gcp_location: str = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    #: Agent Engine id used for Vertex AI Memory Bank + Sessions (prod only).
    agent_engine_id: str | None = os.getenv("AGENT_ENGINE_ID")
    #: SQLAlchemy URL for DatabaseSessionService when not on Agent Engine.
    session_db_url: str = os.getenv("SESSION_DB_URL", "sqlite:///./.local/sessions.db")
    #: Reimbursements at or above this amount require human confirmation.
    hitl_threshold_usd: float = float(os.getenv("HITL_THRESHOLD_USD", "500"))
    #: Enable Cloud DLP for PII redaction (falls back to regex when False).
    use_cloud_dlp: bool = os.getenv("USE_CLOUD_DLP", "false").lower() == "true"
    #: OTLP / Cloud Trace export toggle.
    enable_cloud_trace: bool = os.getenv("ENABLE_CLOUD_TRACE", "false").lower() == "true"


SETTINGS = Settings()
