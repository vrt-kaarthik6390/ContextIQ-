"""Minimal CRUD service for local registry glossary terms."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.metadata.registry.models import RegistryGlossaryTerm


class GlossaryService:
    """Simple CRUD service for business glossary terms in the local registry."""

    async def create_term(
        self,
        session: AsyncSession,
        name: str,
        glossary_name: str = "Business Glossary",
        description: str | None = None,
        synonyms: list[str] | None = None,
    ) -> RegistryGlossaryTerm:
        """Create and persist a glossary term."""
        term = RegistryGlossaryTerm(
            name=name,
            glossary_name=glossary_name,
            description=description,
            synonyms=synonyms or [],
        )
        session.add(term)
        await session.commit()
        await session.refresh(term)
        return term

    async def list_terms(
        self,
        session: AsyncSession,
        query: str | None = None,
    ) -> list[RegistryGlossaryTerm]:
        """List all glossary terms, optionally filtered by substring."""
        rows = (
            await session.scalars(select(RegistryGlossaryTerm).order_by(RegistryGlossaryTerm.name))
        ).all()
        if not query:
            return list(rows)
        needle = query.strip().lower()
        return [
            t
            for t in rows
            if needle in t.name.lower() or (t.description and needle in t.description.lower())
        ]

    async def get_term(
        self,
        session: AsyncSession,
        term_id: UUID,
    ) -> RegistryGlossaryTerm | None:
        """Fetch a glossary term by ID."""
        return await session.get(RegistryGlossaryTerm, term_id)

    async def delete_term(self, session: AsyncSession, term_id: UUID) -> bool:
        """Delete a glossary term by ID."""
        term = await session.get(RegistryGlossaryTerm, term_id)
        if term is None:
            return False
        await session.delete(term)
        await session.commit()
        return True
