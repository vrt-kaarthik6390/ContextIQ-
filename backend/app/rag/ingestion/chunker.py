"""Heading-aware deterministic text chunker with overlap and content hashing."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from app.rag.ingestion.loaders import LoadedSection


@dataclass(slots=True)
class ChunkDraft:
    """Single deterministic chunk prepared for embedding and persistence."""

    chunk_index: int
    title: str
    section_path: str
    page: int | None
    content: str
    content_hash: str


def compute_content_hash(text: str) -> str:
    """Compute SHA-256 hex digest over normalized chunk content."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()


def chunk_sections(
    sections: list[LoadedSection],
    *,
    max_chars: int = 900,
    overlap_chars: int = 150,
) -> list[ChunkDraft]:
    """Split structured document sections into overlapping chunks preserving metadata."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    effective_overlap = max(0, min(overlap_chars, max_chars // 2))
    chunks: list[ChunkDraft] = []
    idx = 0

    for section in sections:
        body = section.text.strip()
        if not body:
            continue
        if len(body) <= max_chars:
            chunks.append(
                ChunkDraft(
                    chunk_index=idx,
                    title=section.title,
                    section_path=section.section_path,
                    page=section.page,
                    content=body,
                    content_hash=compute_content_hash(body),
                )
            )
            idx += 1
            continue

        start = 0
        body_len = len(body)
        while start < body_len:
            end = min(body_len, start + max_chars)
            if end < body_len:
                # Prefer breaking on paragraph or sentence/word boundary near end
                newline_pos = body.rfind("\n", start + max_chars // 2, end)
                space_pos = body.rfind(" ", start + max_chars // 2, end)
                if newline_pos != -1:
                    end = newline_pos
                elif space_pos != -1:
                    end = space_pos
            piece = body[start:end].strip()
            if piece:
                chunks.append(
                    ChunkDraft(
                        chunk_index=idx,
                        title=section.title,
                        section_path=section.section_path,
                        page=section.page,
                        content=piece,
                        content_hash=compute_content_hash(piece),
                    )
                )
                idx += 1
            if end >= body_len:
                break
            next_start = end - effective_overlap
            start = max(start + 1, next_start)

    return chunks
