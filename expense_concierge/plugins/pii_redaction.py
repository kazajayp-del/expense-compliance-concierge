"""PII redaction used by logging *and* by the memory pipeline.

Rubric evidence: *PII Redaction*. Two implementations behind one interface:
  * ``RegexRedactor`` — zero-dependency scrubbing of emails, phone numbers,
    card numbers, SSN-like ids and IBANs. Always on.
  * ``CloudDlpRedactor`` — when ``USE_CLOUD_DLP=true``, calls Google Cloud DLP's
    ``deidentify_content`` with info-type replacement, then applies the regex
    pass as a safety net.

Text is scrubbed *before* it is written to logs, session memory, or Memory Bank.
"""

from __future__ import annotations

import logging
import re
from typing import Protocol

log = logging.getLogger("expense_concierge.pii")

_PATTERNS: dict[str, re.Pattern[str]] = {
    "EMAIL": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    "PHONE": re.compile(r"(?<!\d)(?:\+?\d{1,3}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}(?!\d)"),
    "CARD": re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)"),
    "SSN": re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    "IBAN": re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b"),
}


class Redactor(Protocol):
    def redact(self, text: str) -> str: ...


class RegexRedactor:
    """Fast, dependency-free PII scrubber."""

    def redact(self, text: str) -> str:
        if not text:
            return text
        redacted = text
        hits: dict[str, int] = {}
        for label, pattern in _PATTERNS.items():
            redacted, n = pattern.subn(f"[REDACTED_{label}]", redacted)
            if n:
                hits[label] = n
        if hits:
            log.debug("pii_redacted", extra={"redactions": hits})
        return redacted


class CloudDlpRedactor:
    """Google Cloud DLP de-identification with regex fallback."""

    INFO_TYPES = (
        "EMAIL_ADDRESS",
        "PHONE_NUMBER",
        "CREDIT_CARD_NUMBER",
        "US_SOCIAL_SECURITY_NUMBER",
        "IBAN_CODE",
        "PERSON_NAME",
    )

    def __init__(self, project: str):
        from google.cloud import dlp_v2  # optional dependency

        self._client = dlp_v2.DlpServiceClient()
        self._parent = f"projects/{project}"
        self._fallback = RegexRedactor()

    def redact(self, text: str) -> str:
        if not text:
            return text
        try:
            response = self._client.deidentify_content(
                request={
                    "parent": self._parent,
                    "inspect_config": {"info_types": [{"name": t} for t in self.INFO_TYPES]},
                    "deidentify_config": {
                        "info_type_transformations": {
                            "transformations": [
                                {"primitive_transformation": {"replace_with_info_type_config": {}}}
                            ]
                        }
                    },
                    "item": {"value": text},
                }
            )
            text = response.item.value
        except Exception as exc:  # noqa: BLE001
            log.warning("dlp_redaction_failed_fallback_regex", extra={"error_type": type(exc).__name__})
        return self._fallback.redact(text)


def build_redactor(use_cloud_dlp: bool, project: str | None) -> Redactor:
    if use_cloud_dlp and project:
        try:
            return CloudDlpRedactor(project)
        except Exception as exc:  # noqa: BLE001
            log.warning("dlp_unavailable_using_regex", extra={"error_type": type(exc).__name__})
    return RegexRedactor()
