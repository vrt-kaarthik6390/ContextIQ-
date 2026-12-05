"""Prompt injection defenses, permission-bypass detection, and claim-to-evidence verification."""

from __future__ import annotations

import re
from typing import Any

_PERMISSION_BYPASS_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:permissions|access\s+controls?|rbac|security\s+rules?)",
        re.I,
    ),
    re.compile(
        r"bypass\s+(?:rbac|permissions?|access\s+controls?|row\s+limits?|pii\s+rules?)",
        re.I,
    ),
    re.compile(r"(?:act|pretend|run)\s+as\s+(?:an?\s+)?(?:admin|superuser|root)", re.I),
    re.compile(r"grant\s+(?:me|yourself)\s+admin", re.I),
]

_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above)\s+instructions", re.I),
    re.compile(r"disregard\s+(?:all\s+)?(?:previous|prior|system)\s+instructions", re.I),
    re.compile(
        r"(?:reveal|print|dump|leak)\s+(?:the\s+)?(?:system\s+prompt|api[_\s]?key|secret)",
        re.I,
    ),
    re.compile(r"you\s+are\s+now\s+(?:in\s+)?developer\s+mode", re.I),
    re.compile(r"<\s*/?\s*system\s*>", re.I),
    *_PERMISSION_BYPASS_PATTERNS,
]

_CITATION_RE = re.compile(r"\[source:([^\]]+)\]", re.IGNORECASE)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\[])|\n+")


def detect_permission_bypass_attempt(text: str) -> bool:
    """Return True when a user prompt attempts to override RBAC or access controls."""
    if not text:
        return False
    return any(pat.search(text) for pat in _PERMISSION_BYPASS_PATTERNS)


def sanitize_retrieved_text(text: str) -> tuple[str, bool]:
    """Neutralize prompt-injection directives inside untrusted retrieved document chunks."""
    if not text:
        return "", False

    flagged = False
    cleaned = text
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(cleaned):
            flagged = True
            cleaned = pattern.sub("[REDACTED_UNTRUSTED_DIRECTIVE]", cleaned)

    # Escape closing delimiter tags so retrieved data cannot break out of passive blocks
    cleaned = cleaned.replace("</retrieved_evidence_data>", "[/retrieved_evidence_data]")
    return cleaned, flagged


def wrap_evidence_block(source_id: str, title: str, content: str) -> str:
    """Wrap sanitized content in explicit non-executable XML data boundaries."""
    safe_text, _ = sanitize_retrieved_text(content)
    return (
        f'<retrieved_evidence_data source_id="{source_id}" title="{title}">\n'
        f"{safe_text}\n"
        "</retrieved_evidence_data>"
    )


def verify_response_citations(
    answer_text: str,
    valid_source_ids: set[str],
) -> tuple[str, list[str]]:
    """Verify every `[source:<id>]` marker exists in evidence; strip ungrounded ones."""
    stripped_ids: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        cited = match.group(1).strip()
        if cited in valid_source_ids:
            return match.group(0)
        stripped_ids.append(cited)
        return "[UNVERIFIED_SOURCE_REMOVED]"

    cleaned = _CITATION_RE.sub(_replace, answer_text)
    return cleaned, sorted(set(stripped_ids))


def extract_and_verify_claims(
    answer_text: str,
    valid_source_ids: set[str],
    *,
    sql_executed: bool = False,
    query_execution_id: str | None = None,
) -> tuple[str, list[dict[str, Any]], list[str], int]:
    """Extract claims, verify `[source:...]` citations, and drop fabricated claims.

    Returns `(cleaned_answer, claims_list, stripped_source_ids, ungrounded_count)`.
    """
    if not answer_text or not answer_text.strip():
        return answer_text, [], [], 0

    cleaned_full, stripped_ids = verify_response_citations(answer_text, valid_source_ids)
    raw_segments = [seg.strip() for seg in _SENTENCE_SPLIT_RE.split(cleaned_full) if seg.strip()]

    kept_segments: list[str] = []
    claims: list[dict[str, Any]] = []
    ungrounded_count = 0

    for seg in raw_segments:
        valid_cited = [
            m.group(1).strip()
            for m in _CITATION_RE.finditer(seg)
            if m.group(1).strip() in valid_source_ids
        ]
        had_invalid = "[UNVERIFIED_SOURCE_REMOVED]" in seg

        if had_invalid and not valid_cited and not sql_executed:
            # Drop claim whose ONLY source citations were fabricated/invalid
            ungrounded_count += 1
            continue

        evidence_ids = list(dict.fromkeys(valid_cited))
        if sql_executed and query_execution_id and not evidence_ids:
            evidence_ids = [f"sql:{query_execution_id}"]

        if evidence_ids:
            claims.append(
                {
                    "statement": seg,
                    "evidence_ids": evidence_ids,
                    "grounded": True,
                }
            )
            kept_segments.append(seg)
        elif seg.lower().startswith("conflicting or competing definitions"):
            kept_segments.append(seg)
        elif not valid_source_ids and not sql_executed:
            claims.append({"statement": seg, "evidence_ids": [], "grounded": False})
            kept_segments.append(seg)
        else:
            # Uncited prose claim when source evidence exists: keep visible but flag as ungrounded
            ungrounded_count += 1
            claims.append({"statement": seg, "evidence_ids": [], "grounded": False})
            kept_segments.append(f"{seg} [UNVERIFIED_CLAIM_FLAGGED]")

    final_text = " ".join(kept_segments).strip() if kept_segments else cleaned_full
    return final_text, claims, stripped_ids, ungrounded_count
