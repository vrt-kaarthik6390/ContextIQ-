"""Minimal approval state service for local registry assets."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.metadata.registry.models import RegistryApproval

ApprovalStatus = Literal["draft", "in_review", "approved", "deprecated"]


class ApprovalService:
    """Simple CRUD service for asset approval records (full governance in Phase 5)."""

    async def set_status(
        self,
        session: AsyncSession,
        asset_id: UUID,
        status: ApprovalStatus,
        approved_by: str | None = None,
        notes: str | None = None,
    ) -> RegistryApproval:
        """Create or update approval status for a local registry asset."""
        existing = await session.scalar(
            select(RegistryApproval).where(RegistryApproval.asset_id == asset_id)
        )
        now = datetime.now(UTC)
        approved_at = now if status == "approved" else None

        if existing is None:
            record = RegistryApproval(
                asset_id=asset_id,
                status=status,
                approved_by=approved_by,
                notes=notes,
                approved_at=approved_at,
            )
            session.add(record)
        else:
            existing.status = status
            existing.approved_by = approved_by
            existing.notes = notes
            existing.approved_at = approved_at
            record = existing

        await session.commit()
        await session.refresh(record)
        return record

    async def get_for_asset(
        self,
        session: AsyncSession,
        asset_id: UUID,
    ) -> RegistryApproval | None:
        """Return the approval record for an asset if present."""
        return await session.scalar(
            select(RegistryApproval).where(RegistryApproval.asset_id == asset_id)
        )
