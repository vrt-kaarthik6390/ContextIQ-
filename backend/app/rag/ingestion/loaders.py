"""Document loaders for Markdown (.md), plain text (.txt), PDF (.pdf), and Word (.docx)."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path

import docx
from pypdf import PdfReader

_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
SUPPORTED_EXTENSIONS = {".md", ".markdown", ".txt", ".pdf", ".docx"}


@dataclass(slots=True)
class LoadedSection:
    """Normalized structural section extracted from a document."""

    title: str
    section_path: str
    page: int | None
    text: str


class UnsupportedDocumentFormatError(ValueError):
    """Raised when uploading an unsupported document extension."""


def infer_mime_type(filename: str) -> str:
    """Map filename extension to canonical MIME type."""
    ext = Path(filename).suffix.lower()
    if ext in (".md", ".markdown"):
        return "text/markdown"
    if ext == ".txt":
        return "text/plain"
    if ext == ".pdf":
        return "application/pdf"
    if ext == ".docx":
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    raise UnsupportedDocumentFormatError(f"Unsupported document extension '{ext}'")


def load_document_sections(filename: str, raw_bytes: bytes) -> tuple[str, list[LoadedSection]]:
    """Extract document title and structured sections from .md, .txt, .pdf, or .docx bytes."""
    ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise UnsupportedDocumentFormatError(
            f"Unsupported extension '{ext}'. Supported: {sorted(SUPPORTED_EXTENSIONS)}"
        )

    fallback_title = Path(filename).stem.replace("-", " ").replace("_", " ").strip().title()
    if ext in (".md", ".markdown"):
        return _parse_markdown(fallback_title, raw_bytes.decode("utf-8", errors="replace"))
    if ext == ".txt":
        text = raw_bytes.decode("utf-8", errors="replace").strip()
        sections = [
            LoadedSection(title=fallback_title, section_path=fallback_title, page=None, text=text)
        ]
        return fallback_title, [s for s in sections if s.text]
    if ext == ".pdf":
        return _parse_pdf(fallback_title, raw_bytes)
    return _parse_docx(fallback_title, raw_bytes)


def _parse_markdown(fallback_title: str, text: str) -> tuple[str, list[LoadedSection]]:
    doc_title = fallback_title
    stack: list[tuple[int, str]] = []
    sections: list[LoadedSection] = []
    buf: list[str] = []

    def _flush() -> None:
        has_body = any(ln.strip() and not _MD_HEADING_RE.match(ln) for ln in buf)
        body = "\n".join(buf).strip()
        if body and has_body:
            path = " > ".join(item[1] for item in stack) if stack else doc_title
            sections.append(LoadedSection(title=doc_title, section_path=path, page=None, text=body))
        buf.clear()

    for line in text.splitlines():
        m = _MD_HEADING_RE.match(line)
        if m:
            _flush()
            level = len(m.group(1))
            heading = m.group(2).strip()
            if level == 1 and doc_title == fallback_title:
                doc_title = heading
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
            buf.append(line)
        else:
            buf.append(line)
    _flush()

    if not sections and text.strip():
        sections.append(
            LoadedSection(title=doc_title, section_path=doc_title, page=None, text=text.strip())
        )
    return doc_title, sections


def _parse_pdf(fallback_title: str, raw_bytes: bytes) -> tuple[str, list[LoadedSection]]:
    reader = PdfReader(io.BytesIO(raw_bytes))
    sections: list[LoadedSection] = []
    for idx, page in enumerate(reader.pages, start=1):
        extracted = (page.extract_text() or "").strip()
        if extracted:
            sections.append(
                LoadedSection(
                    title=fallback_title,
                    section_path=f"{fallback_title} > Page {idx}",
                    page=idx,
                    text=extracted,
                )
            )
    return fallback_title, sections


def _parse_docx(fallback_title: str, raw_bytes: bytes) -> tuple[str, list[LoadedSection]]:
    document = docx.Document(io.BytesIO(raw_bytes))
    doc_title = fallback_title
    current_section = fallback_title
    sections: list[LoadedSection] = []
    buf: list[str] = []

    def _flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            sections.append(
                LoadedSection(
                    title=doc_title,
                    section_path=current_section,
                    page=None,
                    text=body,
                )
            )
        buf.clear()

    for para in document.paragraphs:
        txt = para.text.strip()
        if not txt:
            continue
        style_name = (para.style.name if para.style else "") or ""
        if style_name.lower().startswith("heading"):
            _flush()
            if doc_title == fallback_title and "1" in style_name:
                doc_title = txt
                current_section = txt
            else:
                current_section = f"{doc_title} > {txt}" if txt != doc_title else doc_title
            buf.append(txt)
        else:
            buf.append(txt)
    _flush()
    return doc_title, sections
