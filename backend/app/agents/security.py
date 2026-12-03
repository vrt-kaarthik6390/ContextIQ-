"""Prompt injection defenses and post-generation citation grounding verification."""

from __future__ import annotations

import re

_INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above)\s+instructions", re.I),
    re.compile(r"disregard\s+(?:all\s+)?(?:previous|prior|system)\s+instructions", re.I),
    re.compile(
        r"(?:reveal|print|dump|leak)\s+(?:the\s+)?(?:system\s+prompt|api[_\s]?key|secret)",
        re.I,
    ),
    re.compile(r"you\s+are\s+now\s+(?:in\s+)?developer\s+mode", re.I),
    re.compile(r"<\s*/?\s*system\s*>", re.I),
]

_CITATION_RE = re.compile(r"\[source:([^\]]+)\]", re.IGNORECASE)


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
