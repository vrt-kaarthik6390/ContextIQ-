"""Metadata provider management and unified catalog search/asset/lineage API."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.connection.secrets import SecretsError
from app.db.session import get_db_session
from app.metadata.base.adapter import (
    AssetNotFoundError,
    MetadataAdapter,
    MetadataConnectionError,
    UnsupportedOperation,
)
from app.metadata.base.models import (
    LineageGraph,
    MetadataAsset,
    MetadataConnectionTestResult,
)
from app.metadata.providers.factory import (
    MetadataProviderFactory,
    UnsupportedMetadataProviderError,
)
from app.metadata.providers.models import MetadataProviderConfig
from app.observability.audit import record_audit_event
from app.security.auth import AuthenticatedUser, require_roles
from app.security.permissions import extract_table_fqn, resolve_table_access_for_candidates

logger = structlog.get_logger("contextiq.metadata_api")
router = APIRouter(tags=["metadata"])
DbSession = Annotated[AsyncSession, Depends(get_db_session)]


class MetadataProviderCreate(BaseModel):
    """Payload to register an external or local metadata provider."""

    name: str = Field(min_length=1, max_length=120)
    provider_type: str = Field(min_length=1, max_length=32)
    base_url: str | None = Field(default=None, max_length=512)
    token: str | None = Field(default=None, repr=False)
    options: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


class MetadataProviderResponse(BaseModel):
    """Public metadata provider configuration (never exposes tokens)."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    provider_type: str
    base_url: str | None
    options: dict[str, Any]
    is_active: bool
    created_at: datetime
    updated_at: datetime


def _get_factory(request: Request) -> MetadataProviderFactory:
    return request.app.state.metadata_provider_factory


async def _get_provider_or_404(
    provider_id: UUID,
    session: AsyncSession,
) -> MetadataProviderConfig:
    row = await session.get(MetadataProviderConfig, provider_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Metadata provider not found",
        )
    return row


async def _resolve_adapter_or_http_error(
    factory: MetadataProviderFactory,
    session: AsyncSession,
    provider: str | None,
) -> MetadataAdapter:
    try:
        return await factory.resolve_adapter(session=session, provider_name=provider)
    except UnsupportedMetadataProviderError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except MetadataConnectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc


@router.post(
    "/metadata-providers",
    response_model=MetadataProviderResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a metadata catalog provider",
)
async def create_metadata_provider(
    payload: MetadataProviderCreate,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> MetadataProviderResponse:
    _ = user
    """Validate provider type, encrypt token at rest, and persist provider config."""
    factory = _get_factory(request)
    ptype = payload.provider_type.strip().lower()
    if ptype not in factory.SUPPORTED_TYPES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"Unsupported provider_type '{payload.provider_type}'. "
                f"Supported: {', '.join(factory.SUPPORTED_TYPES)}"
            ),
        )
    if ptype != "local_registry" and not payload.base_url:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Provider '{ptype}' requires base_url",
        )

    existing = await session.scalar(
        select(MetadataProviderConfig).where(MetadataProviderConfig.name == payload.name)
    )
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Metadata provider '{payload.name}' already exists",
        )

    encrypted_token: str | None = None
    if payload.token:
        try:
            encrypted_token = factory.cipher.encrypt(payload.token)
        except SecretsError as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=str(exc),
            ) from exc

    row = MetadataProviderConfig(
        name=payload.name,
        provider_type=ptype,
        base_url=payload.base_url,
        encrypted_token=encrypted_token,
        options=payload.options,
        is_active=payload.is_active,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    logger.info(
        "metadata_provider_created",
        provider_id=str(row.id),
        name=row.name,
        provider_type=row.provider_type,
    )
    return MetadataProviderResponse.model_validate(row)


@router.get(
    "/metadata-providers",
    response_model=list[MetadataProviderResponse],
    summary="List registered metadata providers",
)
async def list_metadata_providers(
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> list[MetadataProviderResponse]:
    _ = user
    """List configured metadata providers without credentials."""
    rows = (
        await session.scalars(
            select(MetadataProviderConfig).order_by(MetadataProviderConfig.created_at)
        )
    ).all()
    return [MetadataProviderResponse.model_validate(r) for r in rows]


@router.get(
    "/metadata-providers/{provider_id}",
    response_model=MetadataProviderResponse,
    summary="Get a metadata provider configuration",
)
async def get_metadata_provider(
    provider_id: UUID,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
) -> MetadataProviderResponse:
    _ = user
    """Return metadata provider configuration without credentials."""
    row = await _get_provider_or_404(provider_id, session)
    return MetadataProviderResponse.model_validate(row)


@router.delete(
    "/metadata-providers/{provider_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a metadata provider configuration",
)
async def delete_metadata_provider(
    provider_id: UUID,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> Response:
    """Delete a configured metadata provider."""
    row = await _get_provider_or_404(provider_id, session)
    pname = row.name
    await session.delete(row)
    await session.commit()
    await record_audit_event(
        request.app.state.db_session_factory,
        actor=user.username,
        role=user.role,
        action="metadata_provider_deleted",
        resource=f"metadata_provider:{pname}",
        outcome="allowed",
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/metadata-providers/{provider_id}/test",
    response_model=MetadataConnectionTestResult,
    summary="Test live connectivity for a metadata provider",
)
async def test_metadata_provider(
    provider_id: UUID,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin"))],
) -> MetadataConnectionTestResult:
    _ = user
    """Ping the metadata provider API and verify authentication."""
    row = await _get_provider_or_404(provider_id, session)
    factory = _get_factory(request)
    adapter = factory.build_from_config(row)
    try:
        return await adapter.test_connection()
    except MetadataConnectionError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to connect to metadata provider '{row.name}': {exc}",
        ) from exc
    finally:
        await adapter.close()


@router.get(
    "/metadata/search",
    response_model=list[MetadataAsset],
    summary="Search metadata assets across the selected or active provider",
)
async def search_metadata_assets(
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    q: str = Query(default="*", min_length=1),
    provider: str | None = Query(default=None),
    asset_type: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[MetadataAsset]:
    """Search assets in the chosen metadata provider (falls back to local_registry)."""
    factory = _get_factory(request)
    adapter = await _resolve_adapter_or_http_error(factory, session, provider)
    try:
        if not adapter.capabilities.search:
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail=f"Provider '{adapter.provider_name}' does not support asset search",
            )
        assets = await adapter.search_assets(
            query=q,
            asset_type=asset_type,
            limit=limit,
            offset=offset,
        )
        if user.role == "admin":
            return assets
        access = await resolve_table_access_for_candidates(
            session,
            username=user.username,
            role=user.role,
            candidate_names=[a.qualified_name for a in assets],
            settings=request.app.state.settings,
        )
        denied = set(access.denied_tables)
        return [
            a
            for a in assets
            if (extract_table_fqn(a.qualified_name) or "") not in denied
        ]
    except UnsupportedOperation as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
    except MetadataConnectionError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    finally:
        await adapter.close()


@router.get(
    "/metadata/assets/{asset_id:path}",
    response_model=MetadataAsset,
    summary="Fetch a single normalized metadata asset",
)
async def get_metadata_asset(
    asset_id: str,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    provider: str | None = Query(default=None),
) -> MetadataAsset:
    """Retrieve a single metadata asset with schema, owners, tags, and provenance."""
    factory = _get_factory(request)
    adapter = await _resolve_adapter_or_http_error(factory, session, provider)
    try:
        if not adapter.capabilities.assets:
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail=f"Provider '{adapter.provider_name}' does not support asset retrieval",
            )
        asset = await adapter.get_asset(asset_id)
        if user.role != "admin":
            fqn = extract_table_fqn(asset.qualified_name)
            if fqn:
                access = await resolve_table_access_for_candidates(
                    session,
                    username=user.username,
                    role=user.role,
                    candidate_names=[fqn],
                    settings=request.app.state.settings,
                )
                if fqn in access.denied_tables:
                    raise HTTPException(
                        status_code=status.HTTP_403_FORBIDDEN,
                        detail="Access denied for restricted catalog asset.",
                    )
        return asset
    except AssetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except UnsupportedOperation as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
    except MetadataConnectionError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    finally:
        await adapter.close()


@router.get(
    "/metadata/lineage/{asset_id:path}",
    response_model=LineageGraph,
    summary="Fetch upstream and downstream lineage for a metadata asset",
)
async def get_metadata_lineage(
    asset_id: str,
    request: Request,
    session: DbSession,
    user: Annotated[AuthenticatedUser, Depends(require_roles("admin", "analyst", "viewer"))],
    provider: str | None = Query(default=None),
    depth: int = Query(default=2, ge=1, le=5),
) -> LineageGraph:
    _ = user
    """Retrieve lineage graph for an asset, returning 501 when unsupported."""
    factory = _get_factory(request)
    adapter = await _resolve_adapter_or_http_error(factory, session, provider)
    try:
        if not adapter.capabilities.lineage:
            raise HTTPException(
                status_code=status.HTTP_501_NOT_IMPLEMENTED,
                detail=(f"Provider '{adapter.provider_name}' does not support lineage retrieval"),
            )
        return await adapter.get_lineage(asset_id=asset_id, depth=depth)
    except AssetNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except UnsupportedOperation as exc:
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail=str(exc)) from exc
    except MetadataConnectionError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    finally:
        await adapter.close()
