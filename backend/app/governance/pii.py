"""Pattern-based PII column classification fallback when catalog tags are absent."""

from __future__ import annotations

import re
from typing import Literal

from app.governance.schemas import PiiDetectionResult

PiiCategory = Literal["email", "phone", "name", "ip", "address"]

_PII_PATTERNS: list[tuple[PiiCategory, re.Pattern[str], float]] = [
    (
        "email",
        re.compile(r"(^|_)(e_?mail|email_addr(ess)?|contact_mail)(_|$)", re.IGNORECASE),
        0.92,
    ),
    (
        "phone",
        re.compile(r"(^|_)(phone|mobile|tel|telephone|cell|msisdn)(_|$)", re.IGNORECASE),
        0.90,
    ),
    (
        "ip",
        re.compile(
            r"(^|_)(ip_address|client_ip|remote_ip|source_ip|ipv4|ipv6)(_|$)",
            re.IGNORECASE,
        ),
        0.90,
    ),
    (
        "name",
        re.compile(
            r"(^|_)(first_name|last_name|full_name|customer_name|user_name|surname|given_name)(_|$)",
            re.IGNORECASE,
        ),
        0.82,
    ),
    (
        "address",
        re.compile(
            r"(^|_)(street|address|addr_line\d*|postal_code|zip_code|shipping_address|"
            r"billing_address)(_|$)",
            re.IGNORECASE,
        ),
        0.80,
    ),
]


def classify_column_pii(
    column_name: str,
    qualified_name: str | None = None,
) -> PiiDetectionResult | None:
    """Classify a column name using deterministic regex heuristics when catalog tags are absent.

    Returns an inferred PiiDetectionResult (`inferred=True`) with confidence in `[0.80, 0.92]`,
    or `None` when no PII pattern matches.
    """
    cleaned = column_name.strip().lower()
    if not cleaned:
        return None
    for pii_type, pattern, confidence in _PII_PATTERNS:
        if pattern.search(cleaned):
            return PiiDetectionResult(
                qualified_name=(qualified_name or cleaned).lower(),
                column_name=cleaned,
                pii_type=pii_type,
                sensitivity_class="pii",
                inferred=True,
                confidence=confidence,
            )
    return None
